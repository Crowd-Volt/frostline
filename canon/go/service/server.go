package service

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"log/slog"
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
	"frostline/domain/principal"
	"frostline/ports"
	"frostline/service/authz"
	"frostline/service/calllog"
)

// Limits (design §3, root's rulings 9).
const (
	MaxPerUID     = 8                       // calls one uid may hold at once (root is exempt)
	MaxStoreConns = 32                      // store calls (`_session`, `_owner`) one uid may hold besides, each made by a call above
	QueueBound    = 16                      // calls admitted per device, running or waiting
	CallReadLimit = 5 * time.Second         // time a peer has to send its call frame after it connects
	DrainCap      = 5 * time.Second         // how long a stop waits for calls in flight before it ends them
	KillGrace     = 2 * time.Second         // SIGINT to SIGKILL for a cancelled legacy call (the adapter's)
	exitGrace     = KillGrace + time.Second // how long a drained call has to deliver its exit frame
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
	InputFile     *os.File
	InputApp      *os.File
	Env           map[string]string
	FlowEnv       map[string]string
	LaunchSecrets map[string]string
	Commit        func() error
	// Track hands the server the rest of an input's settle: the call answers now, and run goes on while the call still holds its
	// device's turn. What it returns is carried by the next call on the device that looks at the screen (tails.go). Nil in a
	// call the server did not make (tests): the settle then ends inside the call.
	Track func(run func(ctx context.Context) *Tail)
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
	// Read is what the read stage found for a verb whose Native.Read asks for it (ReadRefused, ReadStatus); nil for every other call.
	Read *ReadAccess
	// Reads is the read gate a handler asks again as the session changes (ReadHanded). The pipeline sets it on every call.
	Reads *ReadGate
	// Caller is who the call is made as, built once by the permission stage (and promoted: c.Principal, c.Team, c.Origin).
	Caller
	TTY    wire.TTY
	Remote bool
}

// LegacyRunner runs a verb through the Python CLI (adapters/pyruntime, wired by cmd/frostline-core).
type LegacyRunner interface {
	Run(ctx context.Context, c *Request) Reply
}

// Config is the service's fixed configuration.
type Config struct {
	// Admission admits connections (api/local over the kernel's credentials and callers.json).
	Admission ports.Admission
	Facts     authz.Facts
	Legacy    LegacyRunner
	// CallLog keeps the call records of the verbs Go handlers serve.
	CallLog *calllog.Log
	// Sessions is the live state the scope stage reads (scope.go). Without it a Go verb's call keeps authz.Decide's
	// verdict: no default device is resolved and a deferral stays a deferral.
	Sessions Sessions
	// Reads is the host the read gate looks at: the session of a device and the owner of its run (readgate.go). Without it a call
	// that needs the gate is refused as unreadable.
	Reads    ReadHost
	Verbs    *Manifest
	Decoders map[string]ArgsDecoder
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
	perUID     map[uint32]int // connections, from accept to the end of the call
	callsUID   map[uint32]int // calls other than store calls, from the decoded verb to the end of the call
	storesUID  map[uint32]int // store calls
	admitting  semaphore
	box        *box
	devices    *devices
	listener   *net.UnixListener // the listener Serve accepts on, so Stop can wake it
	stopped    chan struct{}
	inflight   map[wire.CallID]*running
	acceptDone chan struct{}
	state      State
	reads      *ReadGate
	cfg        Config
	wg         sync.WaitGroup
	seq        uint64
	conns      atomic.Int64
	mu         sync.Mutex
	serving    bool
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
		if native, _ := config.Natives.Lookup(name); config.Reads == nil && native.Read != ReadUndeclared && native.Read != ReadOwn {
			return nil, fmt.Errorf("%w: %s declares read policy %s and the server has no host to read sessions from", ErrNative, name, native.Read)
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
	return &Server{cfg: cfg, reads: &ReadGate{Host: cfg.Reads, Facts: cfg.Facts}, box: newBox(), devices: newDevices(cfg.Clock, cfg.Log), stopped: make(chan struct{}), admitting: make(semaphore, MaxAdmitting),
		acceptDone: make(chan struct{}),
		inflight:   map[wire.CallID]*running{}, perUID: map[uint32]int{}, callsUID: map[uint32]int{}, storesUID: map[uint32]int{}, state: Starting}, nil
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
	go func() { s.wg.Wait(); close(done) }()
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
	w  *wire.Conn
	mu sync.Mutex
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

func (s *Server) refuse(c *conn, verb string, output wire.OutputMode, f *Failure) {
	e := f.Wire()
	switch {
	case f.AsObject:
		e = f.wire(f.Printed(verb))                              // the typed error carries the object too: a typed caller reads the same fields
		_ = c.send(wire.Out{B64: append(f.Printed(verb), '\n')}) // the object the Python CLI prints, whatever the output mode
	case output == wire.OutputJSON:
		// a script's caller parses stdout (see deny): the object has the public class, as the pipeline's answer does
		reply, _ := failureReply(wire.VerbName(verb), e, nextFor(e.Code))
		_ = c.send(wire.Out{B64: append(reply, '\n')}) // best effort: the exit frame carries the same error
	default:
		_ = c.send(wire.Err{B64: []byte("frostline: " + e.Message + "\n")})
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
		s.refuse(c, "", wire.OutputHuman, busy("connections", fmt.Sprintf("this account already has %d Frostline connections open", MaxPerUID+MaxStoreConns)))
		return
	}
	defer s.dropSlot(kuid)
	if !s.admitting.TryAcquire() {
		s.refuse(c, "", wire.OutputHuman, busy("admission", "the Frostline service is admitting too many connections; try again"))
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
	// 1. Kernel identity, before the first byte is read, against the policy file as it is now.
	refusePeer := func(why error) {
		step(CeRefused)
		s.cfg.Log.Warn("refused peer", "uid", kuid, "why", why)
		s.refuse(c, "", wire.OutputHuman, RefusedFailure())
	}
	pol, err := s.cfg.Admission.Current()
	if err != nil || pol == nil {
		refusePeer(errors.Join(errors.New("no caller policy"), err))
		return
	}
	p, err := pol.AdmitConn(raw)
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
		if err := checkSender(pol, wc, p); err != nil {
			step(CeRefused)
			s.cfg.Log.Warn("refused call sender", "uid", p.UID, "why", err)
			s.refuse(c, string(call.Verb), call.Output, RefusedFailure())
			return
		}
	}
	s.serveCall(c, wc, p, pol.Team(), &call, files, step)
}

// commitCheck is the last admission and authorization check: ONE snapshot of the policy decides both halves, so a
// change between two reads (a revoked principal, a team flag) can never be split across them.
//
// p is the connection's principal. A call the service account made for an account (wire Call.ActingFor) is decided again
// as that account's, under the same snapshot: a member removed from the users group since the call began is refused.
func (s *Server) commitCheck(wc *wire.Conn, p principal.Principal, verb *Verb, w *wire.Call, args Args) error {
	pol, err := s.cfg.Admission.Current()
	if err != nil {
		return err
	}
	if senderErr := checkSender(pol, wc, p); senderErr != nil {
		return senderErr
	}
	acting, err := s.actingAs(pol, p, w)
	if err != nil {
		return err
	}
	return s.reauthorize(pol, acting, verb, w, args)
}

// principalFor is actingAs under the policy in force now.
func (s *Server) principalFor(peer principal.Principal, w *wire.Call) (principal.Principal, error) {
	if w.ActingFor == "" {
		return peer, nil
	}
	pol, err := s.cfg.Admission.Current()
	if err != nil {
		return principal.Principal{}, err
	}
	return s.actingAs(pol, peer, w)
}

// actingAs is the principal a call is decided as: the connection's own, or, when the service account makes the call for an
// account (wire Call.ActingFor, set by the front from the SUDO_USER that sudo or the core wrote), that account, under the
// rules admission gives it. A call for an account the box does not admit is an error, never a call as the service. This
// is how the service-side CLI's calls through the front carry the member they serve (REVIEW-1799b P1): the service
// principal is the kit's own jobs, which name nobody.
func (s *Server) actingAs(pol ports.Admitter, p principal.Principal, w *wire.Call) (principal.Principal, error) {
	return pol.Delegate(p, w.ActingFor)
}

// admitSender is checkSender under the policy in force now (one snapshot).
func (s *Server) admitSender(wc *wire.Conn, p principal.Principal) error {
	pol, err := s.cfg.Admission.Current()
	if err != nil {
		return err
	}
	return checkSender(pol, wc, p)
}

// checkSender admits the call's sender (kernel credentials and pidfd of the process that wrote it) under pol and requires
// the same principal as the connection's. It runs when the call arrives, at dispatch and in the commit check.
func checkSender(pol ports.Admitter, wc *wire.Conn, p principal.Principal) error {
	snd := wc.Sender()
	if snd == nil {
		return errors.New("call without a sender")
	}
	q, err := pol.AdmitSender(snd.PID, snd.UID, snd.GID, snd.Pidfd)
	if err != nil {
		return err
	}
	if q.UID != p.UID || q.Role != p.Role || q.Account != p.Account {
		return fmt.Errorf("sender uid %d role %s is not the connection's uid %d role %s", q.UID, q.Role, p.UID, p.Role)
	}
	return nil
}

// reauthorize decides the call again under pol (its team mode) and the host facts as they are: the effect-time half of
// the commit check. A grant that no longer holds refuses the call; for a native verb only a positive grant holds.
func (s *Server) reauthorize(pol ports.Admitter, p principal.Principal, verb *Verb, w *wire.Call, args Args) error {
	made := NewCaller(p, pol.Team(), w.Origin, w.RunOwnerOnly)
	caller := made.Authz()
	if d := authz.Hidden(caller, verb.Name, s.cfg.Facts); d != nil {
		return d
	}
	ctx, cancel := context.WithTimeout(context.Background(), scopeReadLimit)
	defer cancel()
	switch v := s.decide(ctx, caller, verb, w, args).(type) {
	case authz.Denied:
		return v.Denial
	case authz.LegacyOnly:
		if verb.Impl == ImplGo && !s.lateRead(verb.Name, v.Valid()) && !s.lateWrite(verb.Name, v.Valid()) || !v.Valid() {
			return errors.New("the call is no longer authorized")
		}
	case authz.Allowed:
		if !v.Valid() {
			return errors.New("the call is no longer authorized")
		}
	}
	return nil
}

// takeSlot admits a connection before its call frame is read, so it does not yet know whether the call is a store call:
// the ceiling is the sum of both limits, which keeps one account's connections from crowding out another's.
func (s *Server) takeSlot(uid uint32) bool {
	s.mu.Lock()
	defer s.mu.Unlock()
	if uid != 0 && s.perUID[uid] >= MaxPerUID+MaxStoreConns {
		return false
	}
	s.perUID[uid]++
	return true
}

// takeCall holds the account's share for a decoded call: MaxPerUID calls, and besides them MaxStoreConns store calls,
// which the tools of a running call make (a call never fails to read its own session because the account runs other calls).
func (s *Server) takeCall(uid uint32, store bool) (release func(), ok bool) {
	s.mu.Lock()
	defer s.mu.Unlock()
	held, limit := s.callsUID, MaxPerUID
	if store {
		held, limit = s.storesUID, MaxStoreConns
	}
	if uid != 0 && held[uid] >= limit {
		return nil, false
	}
	held[uid]++
	return func() {
		s.mu.Lock()
		defer s.mu.Unlock()
		if held[uid]--; held[uid] <= 0 {
			delete(held, uid)
		}
	}, true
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

func (s *Server) serveCall(c *conn, wc *wire.Conn, peer principal.Principal, team bool, w *wire.Call, files []*os.File,
	step func(CallEvent)) {
	started := time.Now()
	// peer is who the kernel says connected; p is who the call is decided as. They are the same unless the service account
	// made the call for an account (wire Call.ActingFor): every rule below then sees that account, never the service.
	p, actErr := s.principalFor(peer, w)
	if actErr != nil {
		step(CeRefused)
		s.cfg.Log.Warn("refused call made for another account", "uid", peer.UID, "for", w.ActingFor, "why", actErr)
		s.refuse(c, string(w.Verb), w.Output, RefusedFailure())
		return
	}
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
	releaseCall, ok := s.takeCall(p.UID, authz.StoreVerb(verb.Name))
	if !ok {
		step(CeRefused)
		s.refuse(c, string(w.Verb), w.Output, busy("connections", fmt.Sprintf("this account already has %d Frostline calls open", MaxPerUID)))
		return
	}
	var slotOnce sync.Once
	freeCall := func() { slotOnce.Do(releaseCall) } // the call's slot is given back when its reply is sent: a settle watch does not hold it
	defer freeCall()
	// A declared origin can only narrow a call. Privileged forwarding stays
	// on the direct sudo path, and Code Mode always gets the live custody check.
	if w.Origin.Restricted() && verb.Name == "forward" && !forwardLook(w) {
		step(CeRefused)
		s.deny(c, w, p.Account, &authz.Denial{Message: "forward changes require a direct shell as your Unix account",
			Next: "frostline forward ls"})
		return
	}
	// --solo arrives as a typed field (wire SPEC). No handler maps it yet, so refuse it rather than fall through to the
	// caller's default device: the status cutover maps it to the box's single session (TO-W1-core-io-status-solo.md).
	if w.Solo {
		step(CeRefused)
		s.refuse(c, string(w.Verb), w.Output, usage("--solo is not supported for "+string(w.Verb)+" on this service yet"))
		return
	}
	made := NewCaller(p, team, w.Origin, w.RunOwnerOnly) // the caller of this call, made once, here
	w.RunOwnerOnly = made.RunOwnerOnly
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
	caller := made.Authz()
	if d := authz.Hidden(caller, verb.Name, s.cfg.Facts); d != nil {
		step(CeRefused)
		s.deny(c, w, caller.Account, d)
		return
	}
	// A member's device names live in their own namespace (authz.MemberDevice): the call carries the mapped name from here
	// on, to the rules, the native handlers and the legacy verb alike.
	mapped, problem, mapErr := authz.MemberDevice(caller, string(w.Device), s.cfg.Facts)
	if mapErr != nil {
		step(CeRefused)
		s.deny(c, w, caller.Account, &authz.Denial{Message: authz.FactErrorMessage, Next: "frostline doctor   (or ask an admin)"})
		return
	}
	if problem != "" {
		step(CeRefused)
		s.refuse(c, string(w.Verb), w.Output, usage(problem))
		return
	}
	w.Device = wire.DeviceID(mapped)
	decode := s.cfg.Decoders[verb.Name]
	if decode == nil {
		step(CeRefused)
		s.refuse(c, string(w.Verb), w.Output, usage(verb.Name+" is not available through the Frostline service yet"))
		return
	}
	if err := checkLegacyInput(&verb, w.FDs, files); err != nil {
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
		s.refuse(c, string(w.Verb), w.Output, usage(err.Error()))
		return
	}
	if native, registered := s.cfg.Natives.Lookup(verb.Name); registered && verb.Impl == ImplGo && native.Usage != nil {
		if f := native.Usage(args); f != nil { // a wrong call is a usage error whatever the device's state or the caller's rights to it
			step(CeRefused)
			s.refuse(c, string(w.Verb), w.Output, f)
			return
		}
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
	if verb.Name == "test" {
		for i := 1; i < len(files); i++ {
			inputs = append(inputs, Input{Slot: w.FDs[i].Name, Kind: w.FDs[i].Kind, File: files[i]})
		}
	}
	if verb.Name == "push-file" {
		if err := checkPushBindings(args, w.FDs); err != nil {
			step(CeRefused)
			s.refuse(c, string(w.Verb), w.Output, usage(err.Error()))
			return
		}
		if len(files) == 2 {
			inputApp = files[1]
		}
	}
	if verb.Name == "flow" && len(files) == 2 {
		inputApp = files[1]
	}
	if verb.Name == "up" {
		if team && !authz.IsAdmin(caller, s.cfg.Facts) && hasLaunchSecretArgs(args) {
			step(CeRefused)
			s.refuse(c, string(w.Verb), w.Output, usage("--secret-arg is unavailable to team members; use --secret-env"))
			return
		}
		if err := CheckLaunchSecrets(args, w.LaunchSecrets); err != nil {
			step(CeRefused)
			s.refuse(c, string(w.Verb), w.Output, usage(err.Error()))
			return
		}
	}
	step(CeDecoded)
	env := map[string]string{}
	for k, v := range w.Env {
		env[k] = v
	}
	var note string
	if team && caller.Account != "" && !authz.IsAdmin(caller, s.cfg.Facts) {
		note = DropMemberChildEnv(env)
	}
	grant, deferred, denial, refusal := s.permit(caller, &verb, w, args)
	if denial != nil {
		step(CeRefused)
		s.deny(c, w, caller.Account, denial)
		return
	}
	if refusal != nil {
		step(CeRefused)
		s.refuse(c, string(w.Verb), w.Output, refusal)
		return
	}
	// A native handler runs only on a positive grant; a deferral is the legacy CLI's to decide, never a native allowance,
	// except for a registered late-gated read handler, which applies the read gate itself.
	if verb.Impl == ImplGo && !grant.Valid() && !s.lateRead(verb.Name, deferred.Valid()) && !s.lateWrite(verb.Name, deferred.Valid()) {
		step(CeRefused)
		if printed, out, ok := s.nothingRunning(context.Background(), caller, &verb, w, args, deferred); ok {
			if len(printed) > 0 {
				_ = c.send(wire.Out{B64: printed})
			}
			_ = c.send(wire.Exit{Code: out.Code, Error: out.Err})
			return
		}
		s.deny(c, w, caller.Account, &authz.Denial{Message: "this call needs a check Frostline cannot make yet; nothing was done",
			Next: "frostline devices"})
		return
	}
	if !grant.Valid() && !deferred.Valid() {
		return // unreachable: Decide made the verdict
	}
	step(CeAuthorized)
	ctx, cancel := context.WithCancelCause(context.Background())
	defer cancel(nil)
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
	store := authz.StoreVerb(verb.Name)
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
	if !store {
		// The device's actor decides when the call runs: a mutation's turn, the settle of the last input for a call that reads or
		// changes the screen, and what that input left for this call to carry (actor.go, domain/device).
		place, berr = s.devices.admit(ctx, device, deviceCallOf(id, &verb, args.Sub(), p, class, deadline), cancel)
		if berr != nil {
			step(CeRefused)
			s.refuse(c, string(w.Verb), w.Output, berr)
			return
		}
		defer place.finish()
	}
	step(CeQueued)
	if err := c.send(wire.Accepted{Call: id}); err != nil {
		return
	}
	if note != "" {
		_ = c.send(wire.Err{B64: []byte(note)}) // the note the Python CLI printed for the same drop
	}
	var callStdin io.Reader
	if stdin != nil {
		callStdin = stdin
	}
	// commit is the last admission and authorization check, run by the handler (the legacy adapter: right before it
	// starts the CLI) immediately before the call's external effect. See api/wire/SPEC.md, "Admission commit".
	commit := func() error { return s.commitCheck(wc, peer, &verb, w, args) }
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
	call := &Request{Stages: &Stages{}, Commit: commit, Artifact: artifact, Remote: w.Origin == wire.OriginServe && s.cfg.Park != nil, Stdin: callStdin, InputFile: input, InputApp: inputApp, Inputs: inputs, InputKind: inputKind, Stdout: frameWriter{c: c}, Stderr: frameWriter{c: c, err: true}, Args: args, Env: env, FlowEnv: w.FlowEnv, LaunchSecrets: w.LaunchSecrets,
		Caller: made, Deadline: deadline, ID: id, RequestID: model.RequestID(w.ID), Verb: wire.VerbName(verb.Name), Device: w.Device, Output: w.Output, Reply: w.Reply,
		TTY: w.TTY}
	var tailEnd func()
	var carrier *carrier
	if place != nil {
		call.Track = func(run func(ctx context.Context) *Tail) { tailEnd = s.track(place, call, run, deadline) }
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
	// Admission is re-validated at dispatch: the sender may have sandboxed itself, exec'd or exited while queued, or the
	// policy or its groups changed.
	if err := s.admitSender(wc, peer); err != nil {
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
	out, stages := s.dispatch(ctx, &verb, call, mut, started)
	s.carryPrevious(carrier, call, &out, place)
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
	if tailEnd != nil {
		freeCall()
		tailEnd() // the settle goes on after the reply, under the device's turn this call still holds
	}
}

// deviceCallOf is the call as its device's actor sees it.
func deviceCallOf(id wire.CallID, verb *Verb, sub string, p principal.Principal, class Share, deadline time.Time) device.Call {
	return device.Call{ID: string(id), Sender: senderOf(p), Class: class, Deadline: deadline, Screen: settlesFirst(verb),
		Carries: verb.Impl == ImplGo && carriesPrevious(verb.Name), Stops: stopsSettle(verb.Name, sub)}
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
	if verb.Impl != ImplGo || requestedMS > 0 || deadline.IsZero() ||
		!slices.ContainsFunc(args.Flags(), func(flag string) bool { return strings.HasPrefix(flag, "--expect-") }) {
		return deadline
	}
	factor := time.Duration(min(max(scale(), 1), model.TimeScale(maxAwaitedWallTime/maxLegacyWallTime)))
	return deadline.Add(maxLegacyWallTime * factor)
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
func (s *Server) deny(c *conn, w *wire.Call, account string, d *authz.Denial) {
	f := DenialFailure(d).WithText("next", d.Next).WithText("caller", account)
	f.Cmd = string(w.Verb)
	if string(w.Device) != "" {
		f.WithText("device", string(w.Device)).Set("owner", json.RawMessage("null"))
		if d.Owner != "" {
			f.SetText("owner", d.Owner)
		}
	}
	body := f.Printed(f.Cmd)
	e := f.wire(body)
	if w.Output == wire.OutputJSON {
		_ = c.send(wire.Out{B64: append(body, '\n')}) // a script's caller parses stdout (Code Mode reads no other)
	} else {
		_ = c.send(wire.Err{B64: []byte("frostline: " + sentence(d.Message) + "\n  Next:  " + d.Next + "\n")})
	}
	_ = c.send(wire.Exit{Code: ExitFor(f.Class), Error: e})
}

// lateRead reports whether a deferred call may run the verb's Go handler: only a registered late-gated device read, whose
// handler applies the read gate itself.
func (s *Server) lateRead(verb string, deferred bool) bool {
	native, ok := s.cfg.Natives.Lookup(verb)
	return deferred && ok && native.Gate == LateRead
}

// lateWrite reports whether a deferred call may run the verb's Go handler: only a registered late-write verb, whose first host
// step makes the check authz could not.
func (s *Server) lateWrite(verb string, deferred bool) bool {
	native, ok := s.cfg.Natives.Lookup(verb)
	return deferred && ok && native.Gate == LateWrite
}

// concurrent reports whether the verb's calls share their device (Native.Concurrent).
func (s *Server) concurrent(verb string) bool {
	native, ok := s.cfg.Natives.Lookup(verb)
	return ok && native.Concurrent
}

func sentence(m string) string {
	m = strings.TrimSpace(m)
	if m == "" {
		return "Something went wrong."
	}
	m = strings.ToUpper(m[:1]) + m[1:]
	if strings.HasSuffix(m, ".") || strings.HasSuffix(m, "?") || strings.HasSuffix(m, "!") || strings.HasSuffix(m, ")") {
		return m
	}
	return m + "."
}

func isRead(verb string) bool { return authz.IsRead(verb) }

// forwardLook reports a call that only looks at a device's forwards, whatever its origin: `forward ls|address`. They change
// nothing and the legacy CLI answered them as the member like any read, for serve's token scope, an agent's Code Mode and MCP
// tools, and the forced command of an older client alike. `ended` is not one of them: it marks a live forward ended and puts a
// name's DNS socket back (REVIEW-1704 S1) and is the supervisor's own step now; `forward agent` (the box end of a tunnel) never
// comes through the core from any restricted origin: serve answers it itself (cli/serve ForwardPipe).
func forwardLook(w *wire.Call) bool {
	var fields map[string]json.RawMessage // the exact key: a struct would read "Action" as "action" too
	var action string
	if json.Unmarshal(w.Args, &fields) != nil || json.Unmarshal(fields["action"], &action) != nil {
		return false
	}
	switch action {
	case "ls", "address":
		return true
	default:
		return false
	}
}
