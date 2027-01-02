package service

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"log/slog"
	"math"
	"net"
	"os"
	"slices"
	"strconv"
	"strings"
	"sync"
	"sync/atomic"
	"time"

	"frostline/api/wire"
	"frostline/domain/device"
	"frostline/domain/model"
	"frostline/domain/nextstep"
	"frostline/domain/principal"
	"frostline/ports"
	"frostline/private"
	"frostline/schema"
	"frostline/service/authz"
	"frostline/service/calllog"
	"frostline/session"
)

// Limits (design §3, root's rulings 9).
const (
	MaxPerUID     = 8            // calls one uid with up to 4 devices up may hold at once (root is exempt; CallShare)
	MaxCallShare  = 64           // the most calls one uid's share grows to, two for each device up: 32 devices, the most a box was tried with
	MaxStoreConns = 32           // store calls (`_session`, `_owner`) one uid may hold besides, each made by a call above
	MaxDiagCalls  = MaxCallShare // `doctor` and `device list` calls one uid may hold besides its share (the runtime's `_ps` is a store call)
	// MaxConnsPerUID is the connections one uid may hold: each lane's ceiling of calls held and waiting (sharewait.go laneCeiling),
	// so calls waiting in one lane never take the connections another lane was promised (REVIEW-2131 F1).
	MaxConnsPerUID = 2*MaxCallShare + MaxStoreConns + MaxDiagCalls
	ReadsAtOnce    = 8                       // reads that are about no device (`device list`) one uid runs at once; the next wait in line
	QueueBound     = 16                      // calls admitted per device, running or waiting
	MaxPendingRows = 32                      // call-log rows written at once (logCall); a row past them is skipped
	CallReadLimit  = 5 * time.Second         // time a peer has to send its call frame after it connects
	DrainCap       = 5 * time.Second         // how long a stop waits for calls in flight before it ends them
	KillGrace      = 2 * time.Second         // SIGINT to SIGKILL for a cancelled legacy call (the adapter's)
	exitGrace      = KillGrace + time.Second // how long a drained call has to deliver its exit frame
)

// Reply is what a handler reports when it ends.
type Reply struct {
	Err *wire.Error
	// Fallback says why the Python CLI served a call a Go handler took (the tap's listed fallbacks), "" when Go did. The CLI keeps
	// its own call record, so the pipeline adds none.
	Fallback string
	// Row is the reply object the call log keeps for a verb a Go handler serves: what it prints when that is not the typed Result.
	// Without it the log keeps the typed result or the failure reply.
	Row      json.RawMessage
	Result   json.RawMessage
	DeviceNS int64
	Code     int
	Started  bool
	// Own marks a call whose answer is another program's (`device spawn`): its exit status and what it printed are all of it,
	// and the pipeline adds nothing beside them.
	Own bool
	// RowBare keeps the call's arguments out of the call-log row, which then holds the verb's name alone (a bounded logs read's cursor).
	RowBare bool
}

// Input is one attached descriptor beyond a call's first: its slot name and kind with the file.
type Input struct {
	File *os.File
	Slot wire.SlotName
	Kind wire.FDKind
}

// Request is everything a handler gets. No handler reads package state.
type Request struct {
	Deadline time.Time
	// Stages is where the handler's time went, for the finer stages it measures beside the pipeline's own (admit, handler, record).
	Stages        *Stages
	Args          Args
	Stderr        io.Writer
	Stdin         io.Reader
	Stdout        io.Writer
	Artifact      func(wire.Artifact, *os.File) error
	Event         func(wire.Event) error // nil in a call the server did not make
	InputFile     *os.File
	InputApp      *os.File
	Env           map[string]string
	Cwd           string // the caller's folder on this machine, "" for a caller on another one
	FlowEnv       map[string]string
	LaunchSecrets map[string]string
	Commit        func() error
	// Track hands the server the rest of an input's settle: the call answers now, and run goes on while the call still holds its
	// device's turn. What it returns is carried by the next call on the device that looks at the screen (tails.go). Nil in a
	// call the server did not make (tests): the settle then ends inside the call.
	Track func(run func(ctx context.Context) *Tail)
	// StandAside says that this launch only waits now for something outside its device (`up --queue`, in line for the machine) or for a flow
	// whose steps are calls on it (`up --state`), so the device's other calls run meanwhile. Before the launch goes on it calls back and waits for the channel (turn.standAside). Nil in a
	// call the server did not make.
	StandAside func() (back func() <-chan struct{})
	// Calls returns the rows of a device's calls from now on, as the call log keeps them (`live` sends them beside its frames),
	// and the function that stops them; nil in a call the server did not make.
	Calls func(device model.DeviceID) (rows <-chan []byte, stop func())
	// People is the core's book of who drives each device (hold.go): `device hold`, `release` and `ask` keep it, and `device
	// list` shows it; nil in a call the server did not make.
	People *Holds
	// StopAgents ends the inputs an agent's calls are still sending to device (hold.go, stopAgents); nil in a call the server did
	// not make.
	StopAgents func(device string)
	// UpUnderWay says whether an `up` for device is being answered now (hold.go, upUnderWay): its session may not be there for as long
	// as its app is staged. Nil in a call the server did not make.
	UpUnderWay func(device wire.DeviceID) bool
	// AgentClient is the MCP client of the agent session that owns a device (its row in `device list`); nil in a call the
	// server did not make.
	AgentClient func(device string) *session.Client
	// OwnerPass gives the device lookup and the agent client read from one read of the agent session book (Server.ownerPass), for
	// OwnersOnce; nil in a call the server did not make.
	OwnerPass func() (holding func(device, caller string) (role, ends string, mine bool), client func(device string) *session.Client)
	// Previous is what the device's last input did, taken for this call to carry; nil when there is none.
	Previous  *Tail
	InputKind wire.FDKind
	Device    wire.DeviceID
	Verb      wire.VerbName
	Output    wire.OutputMode
	Reply     wire.ReplyMode
	ID        wire.CallID
	RequestID model.RequestID
	// Inputs are the descriptors that follow the first one, in the order the front attached them (a test's --same-path folders).
	Inputs []Input
	// Read is what the read stage found for a verb that declares Native.ReadsSession; nil for every other call.
	Read *ReadAccess
	// Reads is the gate a handler asks again as the session changes (wait). The pipeline sets it on every call.
	Reads *ReadGate
	// Caller is who the call is made as, built once by serveCall (and promoted: c.Principal, c.Origin).
	Caller
	TTY    wire.TTY
	Remote bool
	// StandsIn marks an `up` that another verb makes for a device that stands in for another: its fork, its restart, the Safari that takes
	// its place (ports.BootSpec.StandsIn).
	StandsIn bool
}

// LegacyRunner runs a verb through the Python CLI (adapters/pyruntime, wired by cmd/frostline-core).
type LegacyRunner interface {
	Run(ctx context.Context, c *Request) Reply
}

// Config is the service's fixed configuration.
type Config struct {
	// Admission admits connections (api/local over the kernel's credentials and callers.json).
	Admission ports.Admission
	Legacy    LegacyRunner
	// CallLog keeps the call records of the verbs Go handlers serve.
	CallLog *calllog.Log
	// Sessions is the live state a wait's deadline reads (scope.go). Without it no deadline is scaled.
	Sessions Sessions
	// AgentSessions is the account's agent session book: which session owns a device (custody.go). Without it a Code Mode call is
	// checked by the a-ID name alone.
	AgentSessions AgentSessions
	// ShellOf is the agent session whose agent started a process from a shell of its own, nil for none (session.Store.ShellOf). Without
	// it no call is known to come from one.
	ShellOf func(pid int) *session.Record
	// Private is the account's book of private devices, which the custody check asks at every call (custody.go); nil: a core that
	// keeps none.
	Private *private.Book
	// Reads is the host the read stage looks at: the session of a device (readgate.go). Without it a verb that declares
	// Native.ReadsSession is refused at start.
	Reads ReadHost
	// Pause refuses a call that needs its device running while the device is paused (pause.go); nil refuses none.
	Pause *PauseGate
	// MemoryKill answers a call on a device the kernel ended at its memory ceiling with when and how much (memkill.go); nil
	// answers none so.
	MemoryKill *MemoryKillGate
	Verbs      *Manifest
	Decoders   map[string]ArgsDecoder
	// Natives is every Go verb, registered once (native.go). The manifest says which verbs Go serves; NewServer refuses a
	// registration the manifest does not call Go.
	Natives *Natives
	// Park stores a remote call's artifact over wire.MaxInlineArtifact in the caller's own blob store and returns the sha256
	// the artifact frame announces. Without it such an artifact is sent with its descriptor, which a remote front refuses.
	Park func(ctx context.Context, p principal.Principal, size int64, src *os.File) (string, error)
	// SettleHold marks a device as settling for as long as an input's watch runs after its reply, until the time given at the latest,
	// and returns what ends the mark. The legacy CLI serves verbs the server never admits; it reads the mark to wait for the same
	// settle (adapters/hostfacts settle_hold_linux.go). Nil: no mark.
	SettleHold func(device string, until time.Time) (release func())
	// Release is told, when a call ends, which parked blobs it announced (by Park or by a handler that parked its own). The
	// store holds each of them against eviction while the call runs and keeps them pinned for the pin window after this.
	Release func(p principal.Principal, shas []string)
	Log     *slog.Logger
	Notify  func(state string)
	// Tasks are the core's own work that outlives the call that asked for it (the start of a stop's job): Stop closes them and
	// drains them with the calls. nil is none.
	Tasks *Tasks
	// Clock is the device actors' time (actor.go); nil is the wall clock.
	Clock    Clock
	EnvKeep  EnvKeep
	DrainCap time.Duration
}

// MaxConnections bounds the connections served at once, before anything is known about them.
const MaxConnections = 512

// MaxAdmitting bounds connections between accept and a decoded call frame (peers that connect and send nothing).
const MaxAdmitting = 64

// semaphore is a counting semaphore.
type semaphore chan struct{}

// TryAcquire takes a slot if one is free.
func (s semaphore) TryAcquire() bool {
	select {
	case s <- struct{}{}:
		return true
	default:
		return false
	}
}

// Release frees a slot.
func (s semaphore) Release() { <-s }

// Server is the box service.
type Server struct {
	perUID      map[uint32]int               // connections, from accept to the end of the call
	callsUID    map[uint32]int               // calls other than store calls, from the decoded verb to the end of the call
	upsUID      map[uint32]int               // the `up` calls among them: each is a device being started (takeCall)
	storesUID   map[uint32]int               // store calls
	diagUID     map[uint32]int               // diagnostic calls (authz.Diagnostic)
	shareQ      map[shareLane][]*shareWaiter // the calls waiting for their account's share, first come first served (sharewait.go)
	shareCh     map[uint32]chan struct{}     // closed when uid's share may have room: a call ended, one left the line or an `up` started
	people      Holds                        // who drives each device: a person's holds and the agents' asks, in memory
	admitting   semaphore
	box         *box
	readLines   *readLines
	devices     *devices
	listener    *net.UnixListener // the listener Serve accepts on, so Stop can wake it
	stopped     chan struct{}
	rowWriters  chan struct{} // a slot for each call-log row being written (MaxPendingRows)
	inflight    map[wire.CallID]*running
	acceptDone  chan struct{}
	state       State
	reads       *ReadGate
	cfg         Config
	wg          sync.WaitGroup
	seq         uint64
	conns       atomic.Int64
	rowsSkipped atomic.Int64 // rows skipped because every writer was held up
	mu          sync.Mutex
	serving     bool
}

type running struct {
	cancel context.CancelCauseFunc
	call   *Request
	mut    bool
}

// Causes a running call can end with besides its own completion.
var (
	errCancelled  = errors.New("cancelled by the caller")
	errRestarting = errors.New("the service is restarting")
)

// ErrNotGo is a registered native verb the manifest does not call Go: the pipeline would never run it, so it is dead code.
var ErrNotGo = errors.New("a native verb whose manifest impl is not go")

// NewServer builds a service in state Starting. It refuses a registered verb the manifest does not call Go (ErrNotGo).
func NewServer(config *Config) (*Server, error) {
	for _, name := range config.Natives.Names() {
		if config.Verbs == nil {
			break
		}
		if row, ok := config.Verbs.Lookup(name); !ok || row.Impl != ImplGo {
			return nil, fmt.Errorf("%w: %s", ErrNotGo, name)
		}
	}
	for _, name := range config.Natives.Names() {
		if native, _ := config.Natives.Lookup(name); config.Reads == nil && native.ReadsSession {
			return nil, fmt.Errorf("%w: %s reads the device's session and the server has no host to read sessions from", ErrNative, name)
		}
	}
	cfg := *config
	if cfg.DrainCap == 0 {
		cfg.DrainCap = DrainCap
	}
	if cfg.Log == nil {
		cfg.Log = slog.New(slog.NewTextHandler(io.Discard, nil))
	}
	if cfg.Clock == nil {
		cfg.Clock = wallClock{}
	}
	// a started device's claim holds while the run its launch made is live; an account book that could not open is nil inside
	if book, typed := cfg.AgentSessions.(*session.Store); cfg.AgentSessions != nil && cfg.Sessions != nil && (!typed || book != nil) {
		sessions := cfg.Sessions
		cfg.AgentSessions = cfg.AgentSessions.WithCurrent(func(device string) (string, bool) {
			return sessions.Current(context.Background(), device)
		})
	}
	srv := &Server{cfg: cfg, reads: &ReadGate{Host: cfg.Reads}, box: newBox(), readLines: newReadLines(), devices: newDevices(cfg.Clock, cfg.Log), stopped: make(chan struct{}), admitting: make(semaphore, MaxAdmitting),
		acceptDone: make(chan struct{}), rowWriters: make(chan struct{}, MaxPendingRows),
		inflight: map[wire.CallID]*running{}, perUID: map[uint32]int{}, callsUID: map[uint32]int{}, upsUID: map[uint32]int{}, storesUID: map[uint32]int{}, diagUID: map[uint32]int{}, shareQ: map[shareLane][]*shareWaiter{}, shareCh: map[uint32]chan struct{}{}, state: Starting}
	if sleep := srv.sleeper(); sleep != nil {
		sleep.Clock, sleep.Log = cfg.Clock, cfg.Log
		sleep.Held = func(device string) bool { _, held := srv.people.Held(device); return held }
	}
	return srv, nil
}

// DeviceActors is how many devices have a live actor (tests: idle devices are retired, so it does not grow with names seen).
func (s *Server) DeviceActors() int { return s.devices.Len() }

// State is the service's lifecycle state.
func (s *Server) State() State {
	s.mu.Lock()
	defer s.mu.Unlock()
	return s.state
}

// Step applies a lifecycle event.
func (s *Server) Step(ev Event) error {
	s.mu.Lock()
	defer s.mu.Unlock()
	next, err := Lifecycle().Next(s.state, ev)
	if err != nil {
		return err
	}
	s.cfg.Log.Info("lifecycle", "from", s.state, "event", ev, "to", next)
	s.state = next
	return nil
}

// Serve accepts connections until Stop. The listener stays open (systemd holds the socket), so connections that arrive
// while the service drains wait in the kernel backlog for the next instance instead of being refused.
func (s *Server) Serve(l *net.UnixListener) error {
	s.mu.Lock()
	s.serving, s.listener = true, l
	s.mu.Unlock()
	defer close(s.acceptDone)
	defer func() { // Stop's wake-up deadline is not the listener's next owner's: reset under the lock Stop sets it under
		s.mu.Lock()
		defer s.mu.Unlock()
		_ = l.SetDeadline(time.Time{})
		s.listener = nil
	}()
	for {
		select {
		case <-s.stopped:
			return nil
		default:
		}
		c, err := l.AcceptUnix() // Stop ends this wait by putting a deadline in the past on the listener: an event, not a poll
		if err != nil {
			select {
			case <-s.stopped:
				return nil
			default:
			}
			return fmt.Errorf("accept: %w", err)
		}
		// Every connection costs a goroutine before anything is known about it: bounded box-wide, an excess
		// connection is closed here, before any work.
		if s.conns.Add(1) > MaxConnections {
			s.conns.Add(-1)
			_ = c.Close()
			continue
		}
		s.wg.Add(1)
		go func() {
			defer s.wg.Done()
			defer s.conns.Add(-1)
			s.handle(c)
		}()
	}
}

// Stop drains: no new calls are accepted (they queue in the socket's backlog), calls in flight get DrainCap to end, then
// the rest are cancelled with ServiceRestarting (OutcomeUnknown for a mutation past its effect), and Stop returns once
// every connection has its exit frame or exitGrace passed.
func (s *Server) Stop() {
	if err := s.Step(EvStop); err != nil {
		s.cfg.Log.Warn("stop", "err", err)
	}
	if s.cfg.Notify != nil {
		s.cfg.Notify("STOPPING=1")
	}
	close(s.stopped)
	s.sleeper().Close()
	s.cfg.Tasks.close() // no task starts from here on: one that started is drained below with the calls
	// The accept loop ends first: every connection it took is enrolled in wg before Wait starts.
	s.mu.Lock()
	serving := s.serving
	if s.listener != nil {
		_ = s.listener.SetDeadline(time.Unix(1, 0)) // wakes the blocked accept now
	}
	s.mu.Unlock()
	if serving {
		<-s.acceptDone
	}
	done := make(chan struct{})
	go func() { s.wg.Wait(); s.cfg.Tasks.wait(); close(done) }()
	select {
	case <-done:
	case <-time.After(s.cfg.DrainCap):
		s.mu.Lock()
		if next, err := Lifecycle().Next(s.state, EvDrainCap); err == nil { // Cancelling: what registers from here on is cancelled too
			s.cfg.Log.Info("lifecycle", "from", s.state, "event", EvDrainCap, "to", next)
			s.state = next
		}
		for _, r := range s.inflight {
			r.cancel(errRestarting)
		}
		s.mu.Unlock()
		select {
		case <-done:
		case <-time.After(exitGrace):
		}
	}
	if err := s.Step(EvDrained); err != nil {
		s.cfg.Log.Warn("stop", "err", err)
	}
}

// conn is one connection's sender: frames from the handler's goroutines are serialized.
type conn struct {
	w *wire.Conn
	// device is the one of the call, once it is known: a refusal's next step names it.
	device wire.DeviceID
	mu     sync.Mutex
}

func (c *conn) send(f wire.Frame, files ...*os.File) error {
	c.mu.Lock()
	defer c.mu.Unlock()
	if err := c.w.SetWriteDeadline(time.Now().Add(30 * time.Second)); err != nil {
		return fmt.Errorf("send: %w", err)
	}
	return c.w.Send(f, files...)
}

// frameWriter turns a stream into out or err frames.
type frameWriter struct {
	c   *conn
	err bool
}

func (w frameWriter) Write(p []byte) (int, error) {
	n := 0
	for len(p) > 0 {
		k := min(len(p), wire.MaxChunk)
		var f wire.Frame = wire.Out{B64: p[:k]}
		if w.err {
			f = wire.Err{B64: p[:k]}
		}
		if err := w.c.send(f); err != nil {
			return n, err
		}
		n += k
		p = p[k:]
	}
	return n, nil
}

// whyText is a refusal as a person reads it: what, why when it says so, and the way on when it has one.
func whyText(message string, f *Failure) string {
	text := "frostline: " + message + "\n"
	if f.Why != "" {
		text += "  " + f.Why + "\n"
	}
	for _, line := range f.Said().Lines() {
		text += line + "\n"
	}
	return text
}

func (s *Server) refuse(c *conn, verb string, output wire.OutputMode, f *Failure) {
	e := f.For(c.device).Wire()
	switch {
	case f.AsObject || (output == wire.OutputJSON && len(f.Fields) > 0):
		// a failure with fields of its own (a limit a caller reads: record's host_cap_s) answers with them in a script's JSON, as
		// the pipeline's answer does; the usage stage (#1874) answered them with the public class alone
		e = f.wire(f.Printed(verb))                              // the typed error carries the object too: a typed caller reads the same fields
		_ = c.send(wire.Out{B64: append(f.Printed(verb), '\n')}) // the object the Python CLI prints, whatever the output mode
	case output == wire.OutputJSON:
		// a script's caller parses stdout (see deny): the object has the public class, as the pipeline's answer does
		reply, _ := failureReply(wire.VerbName(verb), e, nextFor(e.Code).Said(string(c.device)))
		_ = c.send(wire.Out{B64: append(reply, '\n')}) // best effort: the exit frame carries the same error
	default: // a person reads the way on too, as a script does in the object
		_ = c.send(wire.Err{B64: []byte(whyText(e.Message, f))})
	}
	_ = c.send(wire.Exit{Code: ExitFor(f.Class), Error: e})
}

func (s *Server) handle(raw *net.UnixConn) {
	// The admission deadline covers peer authentication and the call frame (CallReadLimit from accept).
	wc, err := wire.NewServerConn(raw, time.Now().Add(CallReadLimit))
	if err != nil || wc == nil {
		_ = raw.Close()
		return
	}
	defer func() { _ = wc.Close() }()
	c := &conn{w: wc}
	// The kernel's uid (one getsockopt) takes the account's connection slot before any shared admission work: one
	// account's connections never crowd out another's admission.
	kuid, kerr := s.cfg.Admission.PeerUID(raw)
	if kerr != nil {
		return
	}
	if !s.takeSlot(kuid) {
		s.refuse(c, "", wire.OutputHuman, limitRefusal("connections", fmt.Sprintf("this account already has %d Frostline connections open; retry when one ends", MaxConnsPerUID),
			Limit{Name: "connections", Scope: "account", Value: MaxConnsPerUID, Used: MaxConnsPerUID}, askAgain(), ""))
		return
	}
	defer s.dropSlot(kuid)
	if !s.admitting.TryAcquire() {
		s.refuse(c, "", wire.OutputHuman, busy("admission", "the Frostline service is admitting too many connections").WithStep(askAgain()))
		return
	}
	admitted := false
	defer func() {
		if !admitted {
			s.admitting.Release()
		}
	}()
	state := Received
	step := func(ev CallEvent) {
		next, merr := CallMachine().Next(state, ev)
		if merr != nil {
			s.cfg.Log.Error("call machine", "err", merr)
			return
		}
		state = next
	}
	// 1. Kernel identity, before the first byte is read.
	refusePeer := func(why error) {
		step(CeRefused)
		s.cfg.Log.Warn("refused peer", "uid", kuid, "why", why)
		s.refuse(c, "", wire.OutputHuman, RefusedFailure())
	}
	p, err := s.cfg.Admission.AdmitConn(raw)
	if err != nil {
		refusePeer(err)
		return
	}
	step(CeAuthenticated)
	if p.UID != kuid {
		return // the kernel answered two different uids for one connection: never
	}
	// 2. The call frame, strictly decoded, within the admission deadline.
	f, files, err := c.w.Recv()
	admitted = true
	s.admitting.Release()
	defer func() {
		for _, file := range files {
			_ = file.Close()
		}
	}()
	if err != nil {
		step(CeRefused)
		s.cfg.Log.Info("bad call frame", "uid", p.UID, "err", err)
		return // a malformed frame is not answered
	}
	call, ok := f.(wire.Call)
	if !ok {
		return
	}
	// 3. The process that wrote the call must itself pass admission as the same principal: a connection handed to a
	// sandboxed child, or to anyone else, carries no authority of its own.
	// The connector itself (the usual case) was inspected moments ago; another process is inspected now. Both are
	// inspected again right before the call runs.
	if snd := wc.Sender(); snd == nil || snd.PID != p.PID || snd.UID != p.UID {
		if err := s.admitSender(wc, p); err != nil {
			step(CeRefused)
			s.cfg.Log.Warn("refused call sender", "uid", p.UID, "why", err)
			s.refuse(c, string(call.Verb), call.Output, RefusedFailure())
			return
		}
	}
	s.serveCall(c, wc, p, &call, files, step)
}

// commitCheck is the last admission check: the sender is admitted again, under the host as it is now.
func (s *Server) commitCheck(wc *wire.Conn, p principal.Principal) error { return s.admitSender(wc, p) }

// admitSender admits the call's sender (kernel credentials and pidfd of the process that wrote it) and requires the same principal
// as the connection's. It runs when the call arrives, at dispatch and in the commit check.
func (s *Server) admitSender(wc *wire.Conn, p principal.Principal) error {
	snd := wc.Sender()
	if snd == nil {
		return errors.New("call without a sender")
	}
	q, err := s.cfg.Admission.AdmitSender(snd.PID, snd.UID, snd.GID, snd.Pidfd)
	if err != nil {
		return err
	}
	if q.UID != p.UID || q.Account != p.Account {
		return fmt.Errorf("sender uid %d is not the connection's uid %d", q.UID, p.UID)
	}
	return nil
}

// takeSlot admits a connection before its call frame is read, so it does not yet know whether the call is a store call:
// the ceiling is the sum of both limits, which keeps one account's connections from crowding out another's.
func (s *Server) takeSlot(uid uint32) bool {
	s.mu.Lock()
	defer s.mu.Unlock()
	if uid != 0 && s.perUID[uid] >= MaxConnsPerUID {
		return false
	}
	s.perUID[uid]++
	return true
}

// takeCall holds the account's share for a decoded call: share calls (CallShare of its devices up and of the `up` calls in
// flight, this one among them when it is an `up`: sixteen at once from no device up are not half refused, 12-04), and
// besides them MaxStoreConns store calls,
// which the tools of a running call make (a call never fails to read its own session because the account runs other calls),
// and MaxDiagCalls diagnostic calls (`doctor` and `device list` are what a user runs to learn why the box is busy: neither is refused
// because the account's own calls fill their share. 12-01 canary check 5, `doctor --host` with four devices running).
// A call over its share waits in line for up to wait (sharewait.go) and is refused with the limit only after that; nothing is
// sent anywhere before it holds its share.
func (s *Server) takeCall(uid uint32, starts, store, diag bool, wait time.Duration) (func(), *Failure) {
	key := shareLane{uid: uid, lane: laneOf(store, diag)}
	up := 0
	if key.lane == laneCalls {
		up = s.devicesUp(uid)
	}
	s.mu.Lock()
	release, limit, ok := s.tryTake(key, up, starts, nil)
	if ok || wait <= 0 {
		s.mu.Unlock()
		if ok {
			return release, nil
		}
		return nil, callShareRefusal(limit, store, diag, 0)
	}
	if s.laneHeld(key)+len(s.shareQ[key]) >= laneCeiling(key.lane) { // the line is full: refused at once (REVIEW-2131 F1)
		s.mu.Unlock()
		return nil, callShareRefusal(limit, store, diag, 0)
	}
	me := &shareWaiter{}
	s.shareQ[key] = append(s.shareQ[key], me)
	changed := s.shareChange(uid) // taken with the place in line, under one lock: no release between them goes unseen
	s.mu.Unlock()
	return s.waitShare(key, me, changed, starts, up, limit, wait)
}

// tryTake takes one of key's share for a call if it fits and none waits ahead of it (me is the call's place in line, nil
// for one not in line). Under s.mu. release gives it back; limit is the ceiling the call was held to.
func (s *Server) tryTake(key shareLane, up int, starts bool, me *shareWaiter) (release func(), limit int, ok bool) {
	uid, starting := key.uid, 0
	if starts {
		starting = 1
	}
	held, limit := s.callsUID, CallShare(up+s.upsUID[uid]+starting)
	switch key.lane {
	case laneStore:
		held, limit = s.storesUID, MaxStoreConns
	case laneDiag:
		held, limit = s.diagUID, MaxDiagCalls
	}
	// An `up` whose own start grows the share takes without waiting its turn: it adds at least two places and takes one, so the
	// line is never worse off (REVIEW-2131 F2).
	grows := starting > 0 && CallShare(up+s.upsUID[uid]+starting) > CallShare(up+s.upsUID[uid])
	if line := s.shareQ[key]; uid != 0 && (held[uid] >= limit || (len(line) > 0 && line[0] != me && !grows)) {
		return nil, limit, false
	}
	if me != nil {
		s.dropWaiter(key, me) // the next in line looks again
	}
	held[uid]++
	s.upsUID[uid] += starting
	if starting > 0 {
		s.shareChanged(uid) // an `up` grows the share: the head of the line may fit now
	}
	return func() {
		s.mu.Lock()
		defer s.mu.Unlock()
		if s.upsUID[uid] -= starting; s.upsUID[uid] <= 0 {
			delete(s.upsUID, uid)
		}
		if held[uid]--; held[uid] <= 0 {
			delete(held, uid)
		}
		s.shareChanged(uid)
	}, limit, true
}

// callShare is uid's call share now, as takeCall holds a call to it: CallShare of its devices up and its `up` calls in flight,
// and the calls it holds. A device count that cannot be read counts none, as devicesUp does.
func (s *Server) callShare(uid uint32) Limit {
	up, _ := s.liveDevices(context.Background(), uid)
	s.mu.Lock()
	defer s.mu.Unlock()
	return Limit{Name: "calls", Scope: "account", Value: CallShare(up + s.upsUID[uid]), Used: s.callsUID[uid]}
}

// heldCalls is how many calls of its share uid holds now.
func (s *Server) heldCalls(uid uint32) int {
	s.mu.Lock()
	defer s.mu.Unlock()
	return s.callsUID[uid]
}

// Slots is how many connections uid holds now (tests wait on it instead of on time).
func (s *Server) Slots(uid uint32) int {
	s.mu.Lock()
	defer s.mu.Unlock()
	return s.perUID[uid]
}

func (s *Server) dropSlot(uid uint32) {
	s.mu.Lock()
	defer s.mu.Unlock()
	if s.perUID[uid]--; s.perUID[uid] <= 0 {
		delete(s.perUID, uid)
	}
}

func usage(msg string) *Failure { return Fail(ClassUsage, msg) }

func (s *Server) serveCall(c *conn, wc *wire.Conn, p principal.Principal, w *wire.Call, files []*os.File,
	step func(CallEvent)) {
	started := time.Now()
	if !s.State().Admits() {
		step(CeRefused)
		s.refuse(c, string(w.Verb), w.Output, Fail(ClassServiceRestarting, "the Frostline service is restarting; nothing was sent"))
		return
	}
	verb, ok := s.cfg.Verbs.Lookup(string(w.Verb))
	if !ok || authz.InternalStep(verb.Name) {
		// a step of the core's own verbs is never a command a caller can name, whoever the caller is (REVIEW-1787 B1)
		step(CeRefused)
		s.refuse(c, string(w.Verb), w.Output, usage("unknown command "+string(w.Verb)))
		return
	}
	if w.Device == ports.SoloDevice && verb.Name != "up" {
		// status names the session started without --device "solo", and clients pass that name back. From here on the call
		// has one name for that session, as a call that names no device: custody, the box lane, the session store key and
		// every device-keyed book below see "" (a second name would get its own lane and keys for the same device). up keeps
		// the name, and the device name check refuses it as reserved.
		w.Device = ""
	}
	plain := w.Device == "" && !w.Solo && !w.Pinned && followsPlainUp(verb.Name)
	if plain {
		// before custody and the device name check, so both judge the device the call is sent to
		w.Device = s.plainDevice(verb.Name)
	}
	c.device = w.Device
	// A declared origin can only narrow a call. Privileged forwarding stays
	// on the direct sudo path, and a Code Mode call is checked for custody below (custody.go).
	if forwardStepRefused(w.Origin, verb.Name) {
		step(CeRefused)
		s.deny(c, w, p.Account, &Denied{Denial: authz.Denial{Message: "forward changes require a direct shell as your Unix account"},
			Step: nextstep.Frostline("net", "status")})
		return
	}
	// --solo arrives as a typed field (wire SPEC). No handler maps it yet, so refuse it rather than fall through to the
	// caller's default device: the status cutover maps it to the box's single session (TO-W1-core-io-status-solo.md).
	if w.Solo {
		step(CeRefused)
		s.refuse(c, string(w.Verb), w.Output, usage("--solo is not supported for "+string(w.Verb)+" on this service yet"))
		return
	}
	made := NewCaller(p, w.Origin, w.RunOwnerOnly, w.Pinned, w.Session) // the caller of this call, made once, here
	made.SetCustody(s.holding, s.claim, s.launched, s.release)
	made.SetUse(s.markUsed)
	made.SetShell(s.fromShell(p.PID, w.Session))
	made.SetKey(s.cfg.Private, w.DeviceKey)
	w.DeviceKey = "" // from here on only the custody check's own words hold it
	made.SetShare(func() Limit { return s.callShare(p.UID) })
	w.RunOwnerOnly = made.RunOwnerOnly
	if d := s.custodyRefusal(&made, w, &verb); d != nil {
		// one check for every verb, before anything reads the call's arguments or its device: a Code Mode run never reaches
		// another agent session's device (custody.go)
		step(CeRefused)
		s.deny(c, w, p.Account, d)
		return
	}
	if err := s.cfg.EnvKeep.Check(w.Env); err != nil {
		step(CeRefused)
		s.refuse(c, string(w.Verb), w.Output, usage(err.Error()))
		return
	}
	allowAuto := verb.Name == "up"
	if problem := authz.DeviceNameError(string(w.Device), allowAuto); problem != "" {
		step(CeRefused)
		s.refuse(c, string(w.Verb), w.Output, usage(problem)) // before anything is allocated for the name
		return
	}
	decode := s.cfg.Decoders[verb.Name]
	if decode == nil {
		step(CeRefused)
		s.refuse(c, string(w.Verb), w.Output, usage(verb.Name+" is not available through the Frostline service yet"))
		return
	}
	checked, flowCall := verb, false
	if verb.Name == "test" { // its actions bind their files differently: a flow's folder, a test's products, and none for save
		switch action := callAction(w.Args); action {
		case "flow", "save":
			checked.Name, flowCall = "test "+action, action == "flow"
		}
	}
	if err := checkLegacyInput(&checked, w.FDs, files); err != nil {
		step(CeRefused)
		s.refuse(c, string(w.Verb), w.Output, usage(err.Error()))
		return
	}
	var input *os.File
	var inputKind wire.FDKind
	if len(files) > 0 {
		input, inputKind = files[0], w.FDs[0].Kind
	}
	args, err := decode(w.Args)
	if err != nil {
		step(CeRefused)
		var refused *Failure
		if !errors.As(err, &refused) {
			refused = usage(err.Error())
		}
		s.refuse(c, string(w.Verb), w.Output, refused)
		return
	}
	if native, registered := s.cfg.Natives.Lookup(verb.Name); registered && verb.Impl == ImplGo && native.Usage != nil {
		if f := native.Usage(args); f != nil { // a wrong call is a usage error whatever the device's state or the caller's rights to it
			step(CeRefused)
			s.refuse(c, string(w.Verb), w.Output, f)
			return
		}
	}
	if f := s.pausedRefusal(&verb, w); f != nil { // a paused device's processes are stopped: a call that needs them never waits
		step(CeRefused)
		s.refuse(c, string(w.Verb), w.Output, f)
		return
	}
	if f := s.heldRefusal(&verb, w); f != nil { // a person drives the device: an agent's call that would change it fails fast
		step(CeRefused)
		s.refuse(c, string(w.Verb), w.Output, f)
		s.heldRow(w) // the rail shows the agent tried and was held
		return
	}
	if f := s.memoryKillRefusal(&verb, w); f != nil { // a device the kernel ended at its memory ceiling says so, not only that it ended
		step(CeRefused)
		s.refuse(c, string(w.Verb), w.Output, f)
		return
	}
	if verb.Name == "up" || verb.Name == "relaunch" {
		if w.RunOwnerOnly && len(w.FDs) > 0 {
			step(CeRefused)
			s.refuse(c, string(w.Verb), w.Output, usage("code mode launches require a registered app"))
			return
		}
		if err := checkLaunchAppBinding(args, w.FDs); err != nil {
			step(CeRefused)
			s.refuse(c, string(w.Verb), w.Output, usage(err.Error()))
			return
		}
	}
	var inputApp *os.File
	var inputs []Input
	if takesInputList(verb.Name, flowCall) {
		for i := 1; i < len(files); i++ {
			inputs = append(inputs, Input{Slot: w.FDs[i].Name, Kind: w.FDs[i].Kind, File: files[i]})
		}
	}
	if verb.Name == "state push" {
		if err := checkPushBindings(args, w.FDs); err != nil {
			step(CeRefused)
			s.refuse(c, string(w.Verb), w.Output, usage(err.Error()))
			return
		}
		if len(files) == 2 {
			inputApp = files[1]
		}
	}
	if flowCall && len(files) == 2 {
		inputApp = files[1]
	}
	if verb.Name == "up" {
		if err := CheckLaunchSecrets(args, w.LaunchSecrets); err != nil {
			step(CeRefused)
			s.refuse(c, string(w.Verb), w.Output, usage(err.Error()))
			return
		}
	}
	// The share is taken once the call is known to be well formed and the caller's to make: a call refused for what it is
	// never waits in line first (REVIEW-2131 F4).
	store, diag := authz.StoreVerb(verb.Name), authz.Diagnostic(verb.Name)
	releaseCall, refused := s.takeCall(p.UID, verb.Name == "up", store, diag, shareWait(w.DeadlineMS))
	if refused != nil {
		step(CeRefused)
		s.refuse(c, string(w.Verb), w.Output, refused)
		return
	}
	var slotOnce sync.Once
	freeCall := func() { slotOnce.Do(releaseCall) } // the call's slot is given back when its reply is sent: a settle watch does not hold it
	defer freeCall()
	step(CeDecoded)
	env := map[string]string{}
	for k, v := range w.Env {
		env[k] = v
	}
	if refusal := s.route(&verb, w, args); refusal != nil {
		step(CeRefused)
		s.refuse(c, string(w.Verb), w.Output, refusal)
		return
	}
	step(CeAuthorized)
	ctx, cancel := context.WithCancelCause(context.Background())
	defer cancel(nil)
	leaveDevice, asleep := s.enterDevice(ctx, &verb, w, args) // awake from here until the call's settle watch is over
	defer leaveDevice()
	if asleep != nil {
		step(CeRefused)
		s.refuse(c, string(w.Verb), w.Output, asleep)
		return
	}
	deadline := awaitedDeadline(started, w.DeadlineMS, &verb, args, func() model.TimeScale { return s.timeScale(string(w.Device)) })
	if !deadline.IsZero() {
		var stop context.CancelFunc
		ctx, stop = context.WithDeadline(ctx, deadline)
		defer stop()
	}
	device := w.Device
	if device == "" {
		// A call that names no device runs on the caller's default device, which the CLI resolves: each account gets its
		// own lane, so one member's calls never fill another's queue.
		device = wire.DeviceID("-" + strconv.FormatUint(uint64(p.UID), 10))
	}
	// A store call (`_session`, `_owner`) never reaches a device: it has its own lane in the box (box.go). Every other call is
	// Shared or Exclusive on its device.
	class := Shared
	if verb.Impl == ImplGo && !isRead(verb.Name) && verb.Guard.DeviceGate == "owner" && !s.concurrent(verb.Name) {
		class = Exclusive
	}
	// Read frames from the caller while the call waits and runs: stdin (for a verb that reads it), stdin_eof, cancel; a
	// closed connection, or a frame the verb cannot take, cancels. The reader ends with the call.
	var stdin *stdinQueue
	if verb.Guard.Stdin || verb.Guard.StdinWhen.Matches(w.Args) {
		stdin = newStdinQueue()
		// A cancelled call (the client dropped, a cancel frame, the deadline) wakes a handler blocked reading stdin: the
		// queue is closed as the context ends, not only after the handler returns.
		stopStdin := context.AfterFunc(ctx, stdin.close)
		defer stopStdin()
	}
	readerDone := make(chan struct{})
	go func() { defer close(readerDone); s.readClient(c, stdin, cancel) }()
	defer func() {
		if stdin != nil {
			stdin.close() // the handler's reads end
		}
		_ = wc.Unix().CloseRead() // the reader, which never blocks on the handler, returns from Recv
		<-readerDone
	}()
	s.mu.Lock()
	s.seq++
	id := wire.CallID(fmt.Sprintf("%s-%d", string(w.ID), s.seq))
	s.mu.Unlock()
	leave, berr := s.box.take(p.UID, store)
	if berr != nil {
		step(CeRefused)
		s.refuse(c, string(w.Verb), w.Output, berr)
		return
	}
	defer leave()
	var place *turn
	switch {
	case store:
	case aboutNoDevice(&verb):
		// It has no device to wait for, and no device's queue, wedge or calls are a reason to refuse it: the account's share held it
		// already. What it may cost is bounded here, and by waiting.
		if isRead(verb.Name) {
			leaveReads, full := s.readLines.enter(ctx, s.stopped, p.UID, shareWait(w.DeadlineMS))
			if full != nil {
				step(CeRefused)
				s.refuse(c, string(w.Verb), w.Output, full)
				return
			}
			defer leaveReads()
		}
	default:
		// The device's actor decides when the call runs: a mutation's turn, the settle of the last input for a call that reads or
		// changes the screen, and what that input left for this call to carry (actor.go, domain/device).
		place, berr = s.devices.admit(ctx, device, deviceCallOf(id, &verb, args.Sub(), readsNow(args), overtakes(args), p, class, deadline), cancel)
		if berr != nil {
			step(CeRefused)
			s.refuse(c, string(w.Verb), w.Output, berr)
			return
		}
		defer place.finish()
		// A pause may have run while the call waited for its slot or its turn: the gate asked at admission is asked again (a
		// pause and a resume forget the device, so this is the host's answer now, not the cache's). So may a person's hold.
		if f := s.pausedRefusal(&verb, w); f != nil {
			step(CeRefused)
			s.refuse(c, string(w.Verb), w.Output, f)
			return
		}
		if f := s.heldRefusal(&verb, w); f != nil {
			step(CeRefused)
			s.refuse(c, string(w.Verb), w.Output, f)
			s.heldRow(w)
			return
		}
		if f := s.memoryKillRefusal(&verb, w); f != nil { // and the kernel may have ended it meanwhile
			step(CeRefused)
			s.refuse(c, string(w.Verb), w.Output, f)
			return
		}
	}
	step(CeQueued)
	if err := c.send(wire.Accepted{Call: id}); err != nil {
		return
	}
	var callStdin io.Reader
	if stdin != nil {
		callStdin = stdin
	}
	// commit is the last admission and authorization check, run by the handler (the legacy adapter: right before it
	// starts the CLI) immediately before the call's external effect. See api/wire/SPEC.md, "Admission commit".
	commit := func() error { return s.commitCheck(wc, p) }
	var parkedMu sync.Mutex
	var parked []string
	noteParked := func(sha string) {
		parkedMu.Lock()
		parked = append(parked, sha)
		parkedMu.Unlock()
	}
	if s.cfg.Release != nil {
		defer func() {
			parkedMu.Lock()
			shas := slices.Clone(parked)
			parkedMu.Unlock()
			if len(shas) > 0 {
				s.cfg.Release(p, shas)
			}
		}()
	}
	artifact := func(a wire.Artifact, f *os.File) error {
		if a.Out != "" {
			// A handler that parked its own output (record stop moves its archive into the store) announces the blob. It is
			// noted first: the handler holds the blob against eviction, and the call's end releases that hold whatever
			// happens to the announcement.
			noteParked(a.Out)
			if w.Origin != wire.OriginServe || s.cfg.Park == nil || strings.HasPrefix(string(w.Verb), "_") {
				return errors.New("service: only a remote call's handler announces a parked output")
			}
			return c.send(a)
		}
		// Serve's own plumbing (_blob get) always gets the descriptor: it streams the blob to the client itself.
		if w.Origin != wire.OriginServe || s.cfg.Park == nil || a.Size <= wire.MaxInlineArtifact || strings.HasPrefix(string(w.Verb), "_") {
			return c.send(a, f)
		}
		out, perr := s.cfg.Park(ctx, p, a.Size, f)
		if perr != nil {
			return fmt.Errorf("park output: %w", perr)
		}
		noteParked(out)
		a.Out = out
		return c.send(a)
	}
	call := &Request{Stages: &Stages{}, Calls: s.watchCalls, People: &s.people, StopAgents: s.stopAgents, UpUnderWay: s.upUnderWay, AgentClient: s.agentClient, OwnerPass: s.ownerPass, Commit: commit, Artifact: artifact, Event: func(e wire.Event) error { return c.send(e) }, Remote: w.Origin == wire.OriginServe && s.cfg.Park != nil, Stdin: callStdin, InputFile: input, InputApp: inputApp, Inputs: inputs, InputKind: inputKind, Stdout: frameWriter{c: c}, Stderr: frameWriter{c: c, err: true}, Args: args, Env: env, Cwd: callerFolder(w), FlowEnv: w.FlowEnv, LaunchSecrets: w.LaunchSecrets,
		Caller: made, Deadline: deadline, ID: id, RequestID: model.RequestID(w.ID), Verb: wire.VerbName(verb.Name), Device: w.Device, Output: w.Output, Reply: w.Reply,
		TTY: w.TTY}
	var tailEnd func()
	var carrier *carrier
	if place != nil {
		call.Track = func(run func(ctx context.Context) *Tail) { tailEnd = s.track(place, call, run, deadline) }
		call.StandAside = place.standAside
		carrier = carry(call, place.Previous)
	}
	mut := !isRead(verb.Name)
	s.mu.Lock()
	s.inflight[id] = &running{cancel: cancel, call: call, mut: mut}
	if s.state.cancelsLate() { // registered after the drain's cancellation sweep: it is cancelled here, under the same lock
		cancel(errRestarting)
	}
	s.mu.Unlock()
	defer func() {
		s.mu.Lock()
		delete(s.inflight, id)
		s.mu.Unlock()
	}()
	// A hold taken between the gate above and the line that made this call visible to stopAgents is seen here.
	if f := s.heldRefusal(&verb, w); f != nil {
		step(CeRefused)
		s.refuse(c, string(w.Verb), w.Output, f)
		s.heldRow(w)
		return
	}
	// Admission is re-validated at dispatch: the sender may have sandboxed itself, exec'd or exited while queued, or the
	// policy or its groups changed.
	if err := s.admitSender(wc, p); err != nil {
		step(CeRefused)
		s.cfg.Log.Warn("sender no longer admitted at dispatch", "uid", p.UID, "why", err)
		s.refuse(c, string(w.Verb), w.Output, RefusedFailure())
		return
	}
	if err := ctx.Err(); err != nil {
		step(CeCancelled)
		s.refuse(c, string(w.Verb), w.Output, Fail(ClassTimeout, "the call ended before it ran; nothing was sent"))
		return
	}
	step(CeStarted)
	out, stages, recorded := s.dispatch(ctx, &verb, call, mut, started)
	s.carryPrevious(carrier, call, &out, place)
	if plain {
		out.Err = plainNoSession(out.Err, w.Device)
	}
	switch {
	case out.Err != nil && out.Err.Code == wire.CodeOutcomeUnknown:
		step(CeLost)
	case out.Err != nil && out.Err.Code == wire.CodeServiceRestarting:
		step(CeDrain)
	case out.Err != nil && out.Err.Code == wire.CodeDeadline:
		step(CeDeadline)
	case errors.Is(context.Cause(ctx), errCancelled):
		step(CeCancelled)
	default:
		step(CeFinished)
	}
	_ = c.send(wire.Exit{Code: out.Code, Result: out.Result, Error: out.Err,
		Timing: wire.Timing{DispatchNS: time.Since(started).Nanoseconds() - out.DeviceNS, DeviceNS: out.DeviceNS,
			StagesNS: stages}})
	if recorded != nil { // a row the disk held up past the reply is written before the device's next call runs, or recordHold passes
		select {
		case <-recorded.done:
		case <-time.After(recordHold):
			recorded.release() // pinned by now: it lands in this call's run, after the next call's row; not yet: it is dropped
			s.cfg.Log.Warn("call log row still unwritten; the device's next call may run first", "verb", verb.Name, "call", call.ID,
				"device", call.Device, "hold_ms", recordHold.Milliseconds())
		}
	}
	if tailEnd != nil {
		freeCall()
		tailEnd() // the settle goes on after the reply, under the device's turn this call still holds
	}
}

// aboutNoDevice reports a verb that neither acts on a device nor reads one's screen, whatever device its caller works on
// (`device list`, `app list`, `app add`): it takes no place in a device's queue.
func aboutNoDevice(verb *Verb) bool {
	return verb.Guard.DeviceGate == "exempt" && !settlesFirst(verb) && !carriesPrevious(verb.Name)
}

// deviceCallOf is the call as its device's actor sees it. now is a read of the screen as it is (readsNow): it waits for no settle
// and carries nothing.
func deviceCallOf(id wire.CallID, verb *Verb, sub string, now, overtaking bool, p principal.Principal, class Share, deadline time.Time) device.Call {
	return device.Call{ID: string(id), Sender: senderOf(p), Class: class, Deadline: deadline, Screen: settlesFirst(verb) && !now,
		Overtakes: overtaking && verb.Name == "tap" && verb.Impl == ImplGo,
		Carries:   verb.Impl == ImplGo && carriesPrevious(verb.Name) && !now, Stops: stopsSettle(verb.Name, sub), Ends: verb.Name == "down",
		Alone: verb.Name == "device pause", Reaches: PauseApplies(verb)}
}

const (
	maxLegacyWallTime = 600 * time.Second
	// maxAwaitedWallTime is the most an --expect-* wait adds on a slowed device: a call holds its device's turn and an
	// admission slot while it waits.
	maxAwaitedWallTime = time.Hour
)

// awaitedDeadline is callDeadline, with room for the wait a native input's --expect-* asks for after the input: the
// verb's default plus the most a legacy verb gets. frostline expect bounds its own wait (--expect-timeout, app seconds),
// so on a --time-scale N device the room is N times as long, up to maxAwaitedWallTime. scale is read only for such a call.
func awaitedDeadline(start time.Time, requestedMS int64, verb *Verb, args Args, scale func() model.TimeScale) time.Time {
	deadline := callDeadline(start, requestedMS, verb)
	if verb.Impl == ImplGo && requestedMS <= 0 && !deadline.IsZero() {
		if own, ok := conditionWaitTimeout(args); ok {
			deadline = later(deadline, start.Add(own+conditionWaitGrace))
		}
		if own, ok := askedDownTimeout(args); ok {
			deadline = later(deadline, start.Add(own+downGrace))
		}
		if wait, ok := upQueueWait(args); ok {
			deadline = deadline.Add(wait) // the wait in line is not the launch's own time
		}
	}
	if verb.Impl != ImplGo || requestedMS > 0 || deadline.IsZero() ||
		!slices.ContainsFunc(args.Flags(), func(flag string) bool { return strings.HasPrefix(flag, "--expect-") }) {
		return deadline
	}
	factor := time.Duration(min(max(scale(), 1), model.TimeScale(maxAwaitedWallTime/maxLegacyWallTime)))
	return deadline.Add(maxLegacyWallTime * factor)
}

// conditionWaitGrace is the room a `wait --for` call gets past its own --timeout to answer its timeout reply.
const conditionWaitGrace = 30 * time.Second

// conditionWaitTimeout is the wall time a `wait --for CONDITION --timeout S` asks for. Its --timeout is the wait's own bound
// (wall seconds, up to a day), so the call's deadline must not be the verb's shorter default: `wait --for cache-ready
// --timeout 1800` after an update was cut at 300 s with error deadline while the shared cache was still building.
func conditionWaitTimeout(args Args) (time.Duration, bool) {
	w, ok := TypedArguments(args).(*schema.WaitArgs)
	if !ok || w == nil || len(w.Cond) == 0 || w.Timeout == nil || w.Timeout.Number == nil {
		return 0, false
	}
	s := *w.Timeout.Number
	if math.IsNaN(s) || s <= 0 {
		return 0, false
	}
	return time.Duration(min(s, float64(wire.MaxDeadline)/1000) * float64(time.Second)), true
}

// callerFolder is the folder a call was typed in: none of a call through a context, whose front stands on another machine and says "/".
func callerFolder(w *wire.Call) string {
	if w.Origin.Restricted() || w.Cwd == "/" {
		return ""
	}
	return w.Cwd
}

// upQueueMax is the longest an `up --queue S` waits in one line (the service clamps S to it too); upLineDefault is how long an
// `up` without --queue waits in the box's own line (DESIGN-density-6-admission §9c; frostline_core.ADMIT_WAIT_S).
const (
	upQueueMax    = 1800
	upLineDefault = 600
)

// upQueueWait is the wait in line an `up` may spend before its launch starts: the box's own line while it is at its CPU knee
// or start pace (--queue S, else upLineDefault), then, with --queue S, a team box's line for a device slot (S again).
func upQueueWait(args Args) (time.Duration, bool) {
	u, ok := TypedArguments(args).(*schema.UpArgs)
	if !ok || u == nil {
		return 0, false
	}
	if u.Queue == nil || *u.Queue <= 0 {
		return upLineDefault * time.Second, true
	}
	return 2 * time.Duration(min(*u.Queue, upQueueMax)) * time.Second, true
}

// downGrace is the room a `down --timeout S` call gets past S for the steps around the waits (the last check of `--all`).
const downGrace = time.Minute

// askedDownTimeout is the `down --timeout S` a caller gave. The verb bounds its own waits by it, so the call must not end
// first at the verb's shorter default.
func askedDownTimeout(args Args) (time.Duration, bool) {
	d, ok := TypedArguments(args).(*schema.DownArgs)
	if !ok || d == nil || d.Timeout == nil {
		return 0, false
	}
	s := *d.Timeout
	if math.IsNaN(s) || s <= 0 {
		return 0, false
	}
	return time.Duration(min(s, float64(wire.MaxDeadline)/1000) * float64(time.Second)), true
}

func later(a, b time.Time) time.Time {
	if b.After(a) {
		return b
	}
	return a
}

func callDeadline(start time.Time, requestedMS int64, verb *Verb) time.Time {
	var length time.Duration
	switch {
	case requestedMS > 0:
		length = time.Duration(requestedMS) * time.Millisecond
	case verb.Guard.DefaultDeadlineS != nil && *verb.Guard.DefaultDeadlineS > 0:
		length = time.Duration(*verb.Guard.DefaultDeadlineS * float64(time.Second))
	}
	if verb.Impl == ImplLegacy {
		if length <= 0 || length > maxLegacyWallTime {
			length = maxLegacyWallTime
		}
	}
	if length <= 0 {
		return time.Time{}
	}
	return start.Add(length)
}

// settle maps how the context ended onto the outcome: a drain ends a read ServiceRestarting and a started mutation
// OutcomeUnknown; a deadline likewise ends a started mutation OutcomeUnknown.
func (s *Server) settle(ctx context.Context, out Reply, mut bool) Reply { //nolint:gocritic // a reply is a value
	cause := context.Cause(ctx)
	switch {
	case cause == nil || errors.Is(cause, context.Canceled) && ctx.Err() == nil:
		return out
	case errors.Is(cause, errDeviceRestarted) && mut && out.Started:
		return unknownOutcome("the device's event loop restarted while the call ran; it may have taken effect: look up its receipt")
	case errors.Is(cause, errDeviceRestarted):
		return Fail(ClassServiceRestarting, "the device's event loop restarted while the call ran; run it again").Outcome()
	case errors.Is(cause, errPersonTook):
		return tookOver(out)
	case errors.Is(cause, errRestarting) && mut && out.Started:
		return unknownOutcome("the service restarted while the call ran; it may have taken effect: look up its receipt")
	case errors.Is(cause, errRestarting):
		return Fail(ClassServiceRestarting, "the service restarted while the call ran; run it again").Outcome()
	case errors.Is(cause, context.DeadlineExceeded) && mut && out.Started:
		return unknownOutcome("the call's deadline passed while it ran; it may have taken effect: look up its receipt")
	case errors.Is(cause, context.DeadlineExceeded):
		return Fail(ClassTimeout, "the call's deadline passed").Outcome()
	default:
		return out // cancelled by the caller: the handler's own exit (130 for the legacy CLI)
	}
}

// unknownOutcome is the answer to a started mutation that the service could not see through: it may have taken effect.
func unknownOutcome(message string) Reply {
	f := Fail(ClassOutcomeUnknown, message)
	f.Effect = wire.EffectUnknown
	return f.Outcome()
}

// readClient forwards the caller's frames for one call. It never waits on the handler: stdin is queued (bounded), so a
// cancel, a disconnect or a frame from another process is always read. stdin is nil for a verb that reads none: a stdin
// frame then cancels the call, as does data after stdin_eof, a backlog past MaxStdinBacklog, a closed connection or a
// malformed frame.
func (s *Server) readClient(c *conn, stdin *stdinQueue, cancel context.CancelCauseFunc) {
	if err := c.w.SetReadDeadline(time.Time{}); err != nil {
		cancel(errCancelled)
		return
	}
	for {
		f, files, err := c.w.Recv()
		for _, file := range files {
			_ = file.Close()
		}
		if err != nil {
			cancel(errCancelled)
			return
		}
		switch v := f.(type) {
		case wire.Stdin:
			if stdin == nil || stdin.push(v.B64) != nil {
				cancel(errCancelled)
				return
			}
		case wire.StdinEOF:
			if stdin != nil {
				stdin.closeWrite()
			}
		case wire.Cancel:
			cancel(errCancelled)
		default:
			cancel(errCancelled)
			return
		}
	}
}

// deny answers an authz refusal in the CLI's words and on the CLI's streams: the JSON object frostline_core._refuse emits,
// on stdout, or the human lines on stderr; exit 2.
func (s *Server) deny(c *conn, w *wire.Call, account string, d *Denied) {
	f := DenialFailure(&d.Denial).WithStep(d.Step).WithText("caller", account).For(w.Device)
	f.Cmd = string(w.Verb)
	if d.Rule != "" {
		f = f.WithText("refused_by", d.Rule)
	}
	if string(w.Device) != "" {
		f.WithText("device", string(w.Device)).Set("owner", json.RawMessage("null"))
	}
	body := f.Printed(f.Cmd)
	e := f.wire(body)
	if w.Output == wire.OutputJSON {
		_ = c.send(wire.Out{B64: append(body, '\n')}) // a script's caller parses stdout (Code Mode reads no other)
	} else {
		lines := append([]string{"frostline: " + sentence(d.Message)}, f.Said().Lines()...)
		_ = c.send(wire.Err{B64: []byte(strings.Join(lines, "\n") + "\n")})
	}
	_ = c.send(wire.Exit{Code: ExitFor(f.Class), Error: e})
}

// concurrent reports whether the verb's calls share their device (Native.Concurrent).
func (s *Server) concurrent(verb string) bool {
	native, ok := s.cfg.Natives.Lookup(verb)
	return ok && native.Concurrent
}

// capital is m, not empty, with a capital first letter; iOS, iPhone and iPad begin a sentence as they are.
func capital(m string) string {
	if len(m) > 1 && m[1] >= 'A' && m[1] <= 'Z' {
		return m
	}
	return strings.ToUpper(m[:1]) + m[1:]
}

func sentence(m string) string {
	m = strings.TrimSpace(m)
	if m == "" {
		return "Something went wrong."
	}
	m = capital(m)
	if strings.HasSuffix(m, ".") || strings.HasSuffix(m, "?") || strings.HasSuffix(m, "!") || strings.HasSuffix(m, ")") {
		return m
	}
	return m + "."
}

func isRead(verb string) bool { return authz.IsRead(verb) }

// forwardStepRefused reports a call that names a step of the forward supervisor from an origin that is not a person's own shell:
// `_forward-agent` (the box end of a tunnel: serve answers that stream itself, never through the core) and `_forward-ended` (it
// marks a live forward ended and puts a name's DNS socket back: REVIEW-1704 S1) are privileged. `net status` only looks, from any origin.
func forwardStepRefused(origin wire.Origin, verb string) bool {
	return origin.Restricted() && (verb == "_forward-agent" || verb == "_forward-ended")
}
