package https

import (
	"context"
	"crypto/subtle"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"log/slog"
	"maps"
	"net"
	"net/http"
	"os"
	"slices"
	"strconv"
	"strings"
	"sync"
	"sync/atomic"
	"syscall"
	"time"

	"frostline/api/wire"
	"frostline/internal/sampler"
)

// Limits bound concurrent requests and stalled streams. Zero values take the defaults.
type Limits struct {
	PerToken int // concurrent requests of one token (default 8)
	Total    int // concurrent requests of the server, counted before authentication (default 64)
	// Member bounds the authenticated requests of the serving member across all of its tokens (default 16). Serve runs as
	// one member, so this is the per-member cap of ruling 36; Total, counted before authentication, only bounds strangers.
	Member   int
	CallHead time.Duration // time to receive the call frame (default 10 s)
	Body     time.Duration // longest a PUT body may go without a byte arriving (default 30 s)
	// BodyCap is the longest one PUT body may take in all (default 15 min). A full 8 MiB request therefore needs about
	// 9.3 KB/s on average. Progress is seen per HTTP/2 DATA frame, which MaxReadFrameSize keeps at 16 KiB, so the
	// no-progress limit (Body) asks only for 16 KiB per ¾·Body, under 1 KB/s at the default.
	BodyCap time.Duration
	// Stall is the longest one write to the client or the core, or one read of an artifact descriptor, may go without
	// progress (default 30 s). A healthy stream may be idle between frames for as long as the call runs.
	Stall time.Duration
	// RefusalWindow is how long identical refusals made before a route runs (a bad token, a stale client, a request limit)
	// are folded into one summary line after the first (default 10 s).
	RefusalWindow time.Duration
	// Revalidate is how often a live request's token is checked again (default 2 s, at most MaxRevalidate). A revoked or
	// expired token ends its streams within one interval plus the time to wake a blocked read or write.
	Revalidate time.Duration
	// MaxConns, PreAuthConns, ConnsPerAddr and PreAuthWithin bound the connections a stranger can hold (Server.Listener):
	// in all (default 1024), not yet authenticated (256; a newer one evicts the oldest), from one address (64), and how long
	// a connection may go without an authenticated request (10 s).
	MaxConns, PreAuthConns, ConnsPerAddr int
	PreAuthWithin                        time.Duration
	// ParkTTL is how long a blob stays usable by the token it was announced or uploaded to after its call or upload ends
	// (default 1 h). It should equal the core's pin window: a longer one offers blobs the core may have evicted.
	ParkTTL time.Duration
}

// MaxRevalidate bounds Limits.Revalidate: serve promises that a revoke cuts live streams within 5 s.
const MaxRevalidate = 3 * time.Second

// Config is what a Server needs. Builds are the client binaries the box's kit pins: any other client is refused with
// client_update before its request is read. Builds must name at least one build unless Unpinned, which only tests set.
type Config struct {
	Auth     Authenticator
	Policy   Policy
	Blobs    BlobStore
	Core     Dialer
	Builds   map[Target]Digest
	Pipes    map[wire.VerbName]Pipe // verbs this process answers itself, not the box service; admitted like any call
	Log      *slog.Logger
	Audit    Auditor       // optional: records every authenticated /v2/call (serve always sets it)
	Journal  UploadJournal // optional: keeps each credential's partial uploads across a restart
	Enroller Enroller      // optional: serves POST /v2/enroll; without one the route does not exist
	// ClientKit is optional: serves /i/{code} (with an Enroller) and /v1/client/*; without one those routes do not exist.
	ClientKit ClientKit
	// LoopbackOwn is optional: whether the peer of a loopback connection runs as the account this server runs as (serve asks
	// the kernel). Such a peer's refused invite codes are counted apart from other local accounts', so those accounts cannot
	// keep this account's own laptop, which comes in through an ssh tunnel, from redeeming its invite. Without it every
	// loopback peer is one source per address family.
	LoopbackOwn func(net.Conn) bool
	// Pin is the key of the identity the server is served with (HTTPServer's): /i/{code} writes it into the installer, so
	// every later request of the install is pinned to the key the install line pinned. Required with a ClientKit.
	Pin      Pin
	Limits   Limits
	Unpinned bool
}

// Server serves the /v2 routes. It holds per-token and total request counts and the call ids each token sent recently.
type Server struct {
	inUse          map[TokenName]int
	seen           map[TokenName]*callLog
	holds          map[holdKey]*hold
	perToken       map[tokenKey]int
	refusalWindows map[refusalKey]*refusalWindow
	conns          *connLimiter
	enroll         enrollGate
	now            func() time.Time
	cfg            Config
	total          int
	member         int
	mu             sync.Mutex
}

// Call id dedupe: a client may resend a call frame when HTTP/2 refused its stream, and a stream reset after serve read
// the frame cannot be told apart from one before. Serve remembers each token's call ids for dedupeWindow (at most
// dedupeCap per token, oldest dropped first) and refuses a repeat, so no call runs twice. A resend follows its refusal
// within seconds, so dropping old ids early loses nothing. At most dedupeTokens tokens are tracked; a new one replaces
// the token whose newest id is oldest. Memory is bounded per member (ruling 36): ids are at most 64 bytes.
const (
	dedupeWindow = 15 * time.Minute
	dedupeCap    = 1024
	dedupeTokens = 256
)

// callLog is one token's recent call ids, oldest first.
type callLog struct {
	at  map[wire.CallID]time.Time
	ids []wire.CallID
}

// NewServer checks the configuration, snapshots the build pins and fills in default limits.
func NewServer(config *Config) (*Server, error) {
	if config == nil {
		return nil, fmt.Errorf("%w: no configuration", ErrConfig)
	}
	cfg := *config
	if cfg.Auth == nil || cfg.Policy == nil || cfg.Blobs == nil || cfg.Core == nil || cfg.Log == nil {
		return nil, fmt.Errorf("%w: a server needs an authenticator, a policy, a blob store, a core dialer and a log", ErrConfig)
	}
	if !cfg.Unpinned && len(cfg.Builds) == 0 {
		return nil, fmt.Errorf("%w: no client builds are pinned", ErrConfig)
	}
	if cfg.ClientKit != nil && cfg.Pin == (Pin{}) {
		return nil, fmt.Errorf("%w: a client kit needs the pin of the identity the server is served with", ErrConfig)
	}
	for target, d := range cfg.Builds {
		if !validTarget(string(target)) || d == (Digest{}) {
			return nil, fmt.Errorf("%w: client build pin %q", ErrConfig, target)
		}
	}
	cfg.Builds = maps.Clone(cfg.Builds) // the caller may reuse its map; live requests read this copy only
	defaults := Limits{PerToken: 8, Total: 64, Member: 16, CallHead: 10 * time.Second, Body: 30 * time.Second, BodyCap: 15 * time.Minute,
		Stall: 30 * time.Second}
	if cfg.Limits.PerToken <= 0 {
		cfg.Limits.PerToken = defaults.PerToken
	}
	if cfg.Limits.Member <= 0 {
		cfg.Limits.Member = defaults.Member
	}
	if cfg.Limits.Total <= 0 {
		cfg.Limits.Total = defaults.Total
	}
	if cfg.Limits.CallHead <= 0 {
		cfg.Limits.CallHead = defaults.CallHead
	}
	if cfg.Limits.Body <= 0 {
		cfg.Limits.Body = defaults.Body
	}
	if cfg.Limits.BodyCap <= 0 {
		cfg.Limits.BodyCap = defaults.BodyCap
	}
	if cfg.Limits.Stall <= 0 {
		cfg.Limits.Stall = defaults.Stall
	}
	if cfg.Limits.MaxConns <= 0 {
		cfg.Limits.MaxConns = defaultMaxConns
	}
	if cfg.Limits.PreAuthConns <= 0 {
		cfg.Limits.PreAuthConns = defaultPreAuthConns
	}
	if cfg.Limits.ConnsPerAddr <= 0 {
		cfg.Limits.ConnsPerAddr = defaultConnsPerAddr
	}
	if cfg.Limits.PreAuthWithin <= 0 {
		cfg.Limits.PreAuthWithin = defaultPreAuthWithin
	}
	if cfg.Limits.ParkTTL <= 0 {
		cfg.Limits.ParkTTL = time.Hour
	}
	if cfg.Limits.RefusalWindow <= 0 {
		cfg.Limits.RefusalWindow = defaultRefusalWindow
	}
	if cfg.Limits.Revalidate <= 0 {
		cfg.Limits.Revalidate = 2 * time.Second
	}
	if cfg.Limits.Revalidate > MaxRevalidate {
		return nil, fmt.Errorf("%w: revalidation every %s is over the %s a revoke may take", ErrConfig, cfg.Limits.Revalidate, MaxRevalidate)
	}
	srv := &Server{cfg: cfg, conns: newConnLimiter(&cfg.Limits), inUse: make(map[TokenName]int), seen: make(map[TokenName]*callLog), holds: make(map[holdKey]*hold), perToken: make(map[tokenKey]int), now: time.Now}
	srv.restore()
	return srv, nil
}

// HTTPServer returns an HTTP/2-only server for the handler with header, idle and size limits.
func (s *Server) HTTPServer(id *Identity) *http.Server {
	protocols := new(http.Protocols)
	protocols.SetHTTP2(true)
	return &http.Server{
		HTTP2:             serverHTTP2(),
		Handler:           s.Handler(),
		TLSConfig:         ServerTLS(&id.Cert),
		Protocols:         protocols,
		ReadHeaderTimeout: 5 * time.Second,
		IdleTimeout:       2 * time.Minute,
		MaxHeaderBytes:    16 << 10,
		ErrorLog:          slog.NewLogLogger(s.cfg.Log.Handler(), slog.LevelDebug), // a stranger's failed handshake is not a warning
		ConnContext:       WithConn,
	}
}

type connKey struct{}

// WithConn records a connection in the context of its requests, so a revoke can close one whose client stopped reading.
// HTTPServer sets it; a test that replaces ConnContext must call it too.
func WithConn(ctx context.Context, c net.Conn) context.Context {
	return context.WithValue(ctx, connKey{}, c)
}

// revokeGrace is how long a handler may take to leave after its token was revoked before its connection is closed. A
// client whose TCP connection is frozen blocks serve's write below any HTTP/2 deadline, so the deadlines alone cannot
// promise the cut; closing the connection can (the other streams of that connection end too, and the client reconnects).
const revokeGrace = time.Second

// serverHTTP2 is the HTTP/2 configuration of serve. Few streams per connection keep one unauthenticated connection from
// holding the total cap; small DATA frames let the body deadline see progress on a slow link (a client sends frames up to
// this size, and Go's default lets it send 512 KiB at once); pings and a write timeout let a dead peer go.
func serverHTTP2() *http.HTTP2Config {
	return &http.HTTP2Config{MaxConcurrentStreams: MaxStreams, MaxReadFrameSize: 16 << 10, SendPingTimeout: 30 * time.Second,
		PingTimeout: 15 * time.Second, WriteByteTimeout: 30 * time.Second}
}

// Handler routes /v2/call, /v2/blob/{sha256}, /v2/out/{sha256}, with an Enroller /v2/enroll and with a ClientKit /v1/client/* (and /i/{code} when both are set). Every other path is not_found.
func (s *Server) Handler() http.Handler {
	mux := http.NewServeMux()
	mux.Handle("POST /v2/call", s.guard(s.call))
	mux.Handle("HEAD /v2/blob/{digest}", s.guard(s.blobStat))
	mux.Handle("PUT /v2/blob/{digest}", s.guard(s.blobPut))
	mux.Handle("GET /v2/out/{digest}", s.guard(s.outGet))
	if s.cfg.Enroller != nil {
		mux.HandleFunc("POST /v2/enroll", s.enrollRoute)
	}
	if s.cfg.ClientKit != nil {
		s.clientRoutes(mux)
	}
	mux.HandleFunc("/", func(w http.ResponseWriter, _ *http.Request) {
		refuse(w, KindNotFound, "no such route")
	})
	return mux
}

type handler func(w http.ResponseWriter, r *http.Request, grant Grant)

// guard runs the checks every route shares, in this order: protocol, client build, total limit, token, token limit.
// The total limit comes before the token so unauthenticated requests cannot queue unbounded work in the token store.
func (s *Server) guard(next handler) http.Handler { return s.guardWith(next, true) }

// guardAny is guard without the client-build check: the routes a stale client uses to get a current one.
func (s *Server) guardAny(next handler) http.Handler { return s.guardWith(next, false) }

func (s *Server) guardWith(next handler, checkBuild bool) http.Handler {
	return http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.ProtoMajor != 2 {
			s.noteRefusal(r, "", KindProtocol)
			refuse(w, KindProtocol, "HTTP/2 is required")
			return
		}
		var stale bool
		var build Build
		var want Digest
		if !s.cfg.Unpinned && checkBuild {
			var ok, pinned bool
			build, ok = parseBuild(r.Header.Get(HeaderClient))
			want, pinned = s.cfg.Builds[build.Target]
			stale = !ok || !pinned || subtle.ConstantTimeCompare(build.Digest[:], want[:]) != 1
		}
		if !s.acquireTotal() {
			s.noteRefusal(r, "", KindLimit)
			refuse(w, KindLimit, "serve is at its request limit")
			return
		}
		defer s.releaseTotal()
		grant, err := s.authenticate(r)
		if stale {
			// A stale client always learns to update, before its body is read. Only an authenticated one learns which
			// build the kit pins: the digest fingerprints the kit.
			if err != nil {
				want = Digest{}
			}
			s.noteRefusal(r, grant.Name, KindClientUpdate)
			refuseUpdate(w, build.Target, want)
			return
		}
		if err != nil {
			s.noteRefusal(r, "", KindAuth)
			refuse(w, KindAuth, err.Error())
			return
		}
		if !s.acquireToken(grant.Name) {
			s.noteRefusal(r, grant.Name, KindLimit)
			refuse(w, KindLimit, "too many concurrent requests for this token")
			return
		}
		if !s.acquireMember() {
			s.releaseToken(grant.Name)
			s.noteRefusal(r, grant.Name, KindLimit)
			refuse(w, KindLimit, "too many concurrent requests for this account")
			return
		}
		release := sync.OnceFunc(func() {
			s.releaseMember()
			s.releaseToken(grant.Name)
		})
		defer release()
		s.markAuthed(r.Context())
		ctx, cancel := context.WithCancelCause(context.WithValue(r.Context(), slotsKey{}, release))
		defer cancel(nil)
		defer s.watch(ctx, cancel, w, grant)()
		next(w, r.WithContext(ctx), grant)
	})
}

// slotsKey holds the func that gives back a request's per-token and per-member slots, once.
type slotsKey struct{}

// errRevoked is the cause of a request cut because its token was revoked or expired.
var errRevoked = errors.New("https: the token was revoked")

// watch asks the authenticator about grant every Limits.Revalidate while the request runs. When the grant is withdrawn it
// cancels the request's context with errRevoked and wakes a blocked read or write on the connection. The returned func
// stops the watcher and waits for it, so nothing touches w after the handler returns.
func (s *Server) watch(ctx context.Context, cancel context.CancelCauseFunc, w http.ResponseWriter, grant Grant) func() {
	rv, ok := s.cfg.Auth.(Revalidator)
	if !ok {
		return func() {}
	}
	rc := http.NewResponseController(w)
	conn, _ := ctx.Value(connKey{}).(net.Conn)
	var closer atomic.Pointer[time.Timer]
	done := make(chan struct{})
	stopped := make(chan struct{})
	var wake func() <-chan struct{}
	if w, can := s.cfg.Auth.(Waker); can {
		wake = w.Changed
	}
	watching, stopWatching := context.WithCancel(ctx)
	go func() {
		defer close(stopped)
		go func() { // done ends the watch like the request's own end does
			select {
			case <-done:
				stopWatching()
			case <-watching.Done():
			}
		}()
		_ = sampler.Wake(watching, sampler.RevokeCheck, s.cfg.Limits.Revalidate, wake, func(context.Context) (bool, error) {
			if rv.Valid(ctx, grant) {
				return false, nil
			}
			if err := ctx.Err(); err != nil {
				return true, err // the request ended on its own: that is not a revoke
			}
			cancel(errRevoked) // first: a write that sets its deadline after the next lines sees the cancel
			_ = rc.SetReadDeadline(time.Now())
			_ = rc.SetWriteDeadline(time.Now())
			if conn != nil {
				closer.Store(time.AfterFunc(revokeGrace, func() { _ = conn.Close() }))
			}
			return true, nil
		})
		stopWatching()
	}()
	return func() {
		close(done)
		<-stopped
		if t := closer.Load(); t != nil {
			t.Stop() // the handler left in time
		}
	}
}

// authenticate checks the bearer token. Its error is the refusal message.
func (s *Server) authenticate(r *http.Request) (Grant, error) {
	token, ok := strings.CutPrefix(r.Header.Get("Authorization"), "Bearer ")
	if !ok || token == "" {
		return Grant{}, errors.New("a bearer token is required")
	}
	grant, err := s.cfg.Auth.Authenticate(r.Context(), token)
	if err != nil {
		if !errors.Is(err, ErrAuth) {
			s.cfg.Log.ErrorContext(r.Context(), "token store failed", "err", err)
		}
		return Grant{}, errors.New("token refused")
	}
	return grant, nil
}

func (s *Server) acquireTotal() bool {
	s.mu.Lock()
	defer s.mu.Unlock()
	if s.total >= s.cfg.Limits.Total {
		return false
	}
	s.total++
	return true
}

func (s *Server) releaseTotal() {
	s.mu.Lock()
	defer s.mu.Unlock()
	s.total--
}

func (s *Server) acquireToken(name TokenName) bool {
	s.mu.Lock()
	defer s.mu.Unlock()
	if s.inUse[name] >= s.cfg.Limits.PerToken {
		return false
	}
	s.inUse[name]++
	return true
}

func (s *Server) acquireMember() bool {
	s.mu.Lock()
	defer s.mu.Unlock()
	if s.member >= s.cfg.Limits.Member {
		return false
	}
	s.member++
	return true
}

func (s *Server) releaseMember() {
	s.mu.Lock()
	defer s.mu.Unlock()
	s.member--
}

func (s *Server) releaseToken(name TokenName) {
	s.mu.Lock()
	defer s.mu.Unlock()
	if s.inUse[name]--; s.inUse[name] == 0 {
		delete(s.inUse, name)
	}
}

// firstUse records a call id for a token and reports whether the token had not sent it within the window.
func (s *Server) firstUse(name TokenName, id wire.CallID) bool {
	now := s.now()
	s.mu.Lock()
	defer s.mu.Unlock()
	recent := s.seen[name]
	if recent == nil {
		if len(s.seen) >= dedupeTokens {
			s.forgetStalestToken()
		}
		recent = &callLog{at: make(map[wire.CallID]time.Time)}
		s.seen[name] = recent
	}
	for len(recent.ids) > 0 && (len(recent.ids) >= dedupeCap || now.Sub(recent.at[recent.ids[0]]) > dedupeWindow) {
		delete(recent.at, recent.ids[0])
		recent.ids = recent.ids[1:]
	}
	if _, seen := recent.at[id]; seen {
		return false
	}
	for other, log := range s.seen { // drop other tokens' logs whose ids have all expired (revoked or idle names)
		if n := len(log.ids); other != name && (n == 0 || now.Sub(log.at[log.ids[n-1]]) > dedupeWindow) {
			delete(s.seen, other)
		}
	}
	recent.at[id] = now
	recent.ids = append(recent.ids, id)
	return true
}

// forget removes a call id recorded by firstUse, and the token's log once it is empty (REVIEW-1599-r1 B1, N2).
func (s *Server) forget(name TokenName, id wire.CallID) {
	s.mu.Lock()
	defer s.mu.Unlock()
	recent := s.seen[name]
	if recent == nil {
		return
	}
	if _, ok := recent.at[id]; ok {
		delete(recent.at, id)
		recent.ids = slices.DeleteFunc(recent.ids, func(other wire.CallID) bool { return other == id })
	}
	if len(recent.ids) == 0 {
		delete(s.seen, name)
	}
}

// forgetStalestToken drops the call log whose newest id is oldest. The caller holds s.mu.
func (s *Server) forgetStalestToken() {
	var stalest TokenName
	var newest time.Time
	first := true
	for name, recent := range s.seen {
		var last time.Time
		if n := len(recent.ids); n > 0 {
			last = recent.at[recent.ids[n-1]]
		}
		if first || last.Before(newest) {
			stalest, newest, first = name, last, false
		}
	}
	delete(s.seen, stalest)
}

// ForceScope applies a token's device scope to a call: a pinned token's single device is filled in, a device outside the
// token's list is refused, and the call is marked pinned exactly when the token is (wire.Call.Pinned: whatever the client
// sent, the core reads the token's pin). It never widens a call.
func ForceScope(grant Grant, call *wire.Call) error {
	call.Pinned = len(grant.Devices) > 0
	switch {
	case len(grant.Devices) == 0:
		return nil
	case call.Device == "" && len(grant.Devices) == 1:
		call.Device = grant.Devices[0]
		return nil
	case call.Device == "":
		return fmt.Errorf("%w: this token is pinned to several devices; name one with --device", ErrScope)
	case slices.Contains(grant.Devices, call.Device):
		return nil
	default:
		return fmt.Errorf("%w: this token cannot use device %s", ErrScope, call.Device)
	}
}

func (s *Server) call(w http.ResponseWriter, r *http.Request, grant Grant) {
	ctx := r.Context()
	rc := http.NewResponseController(w)
	started := time.Now()
	ev := Event{Token: grant.Name, Route: "call", Outcome: "refused:" + string(KindProtocol)}
	defer func() {
		if s.cfg.Audit != nil {
			ev.At, ev.Elapsed = started, time.Since(started)
			s.cfg.Audit.Record(&ev)
		}
	}()
	deny := func(k Kind, message string) {
		ev.Outcome = "refused:" + string(k)
		refuse(w, k, message)
	}
	if err := rc.SetReadDeadline(time.Now().Add(s.cfg.Limits.CallHead)); err != nil {
		deny(KindProtocol, "the transport cannot bound the call frame")
		return
	}
	slots, err := parseSlots(r.Header.Get(HeaderSlots))
	if err != nil {
		deny(KindProtocol, err.Error())
		return
	}
	frame, err := wire.ReadFrame(r.Body, wire.FromClient, true)
	if err != nil {
		deny(KindProtocol, "the request must start with a call frame")
		return
	}
	decoded, ok := frame.(wire.Call)
	call := &decoded
	if !ok || !sameSlots(call.FDs, slots) {
		deny(KindProtocol, "the call's descriptors and the slot header differ")
		return
	}
	ev.Verb, ev.Device = call.Verb, call.Device
	if err = rc.SetReadDeadline(time.Time{}); err != nil {
		deny(KindProtocol, "the transport cannot clear the read deadline")
		return
	}
	if !s.firstUse(grant.Name, call.ID) {
		deny(KindDuplicate, "this call id was already received; the first call may have run")
		return
	}
	// A refusal before the call frame is sent to the core leaves nothing run: forget the id, so the client's resend (after
	// a re-upload, a policy or core restart) is accepted. Once the send is attempted the outcome is ambiguous: keep it.
	sent := false
	defer func() {
		if !sent {
			s.forget(grant.Name, call.ID)
		}
	}()
	err = s.admit(ctx, grant, call)
	ev.Device = call.Device // as the token forced it
	if err != nil {
		if errors.Is(err, ErrScope) {
			deny(KindScope, err.Error())
		} else {
			s.cfg.Log.ErrorContext(ctx, "policy failed", "err", err)
			deny(KindUnavailable, "the policy could not decide")
		}
		return
	}
	var rewrite func(*wire.Exit)
	if call.Verb == "_blob" {
		if rewrite, err = s.bundleGuard(ctx, grant, call); err != nil {
			switch {
			case errors.Is(err, ErrScope):
				deny(KindScope, err.Error())
			case errors.Is(err, ErrBlobMissing):
				deny(KindBlobMissing, err.Error())
			default:
				s.cfg.Log.ErrorContext(ctx, "bundle check failed", "err", err)
				deny(KindUnavailable, "the blob store failed")
			}
			return
		}
	}
	files, err := s.openSlots(ctx, grant, slots)
	if err != nil {
		var refused *BlobError
		switch {
		case errors.Is(err, ErrBlobMissing):
			deny(KindBlobMissing, err.Error())
		case errors.As(err, &refused):
			deny(BlobRefusalKind(refused.Refusal), refused.Message)
		case errors.Is(err, ErrScope):
			deny(KindScope, "the box refused this account the blob store")
		default:
			s.cfg.Log.ErrorContext(ctx, "blob open failed", "err", err)
			deny(KindUnavailable, "the blob store failed")
		}
		return
	}
	if _, piped := s.cfg.Pipes[call.Verb]; piped && strings.ContainsAny(string(call.Verb), " \t") { // only PipeVerb's own mapping may make a pipe key with a space in it (a path verb, `state clear`, has no pipe)
		closeAll(files)
		deny(KindProtocol, "unknown verb")
		return
	}
	conn, err := s.open(ctx, grant, call.Verb)
	if err != nil {
		closeAll(files)
		if errors.Is(err, ErrPipeBusy) {
			deny(KindLimit, err.Error())
			return
		}
		s.cfg.Log.ErrorContext(ctx, "core unreachable", "err", err)
		deny(KindUnavailable, "the box service is not answering")
		return
	}
	stop := context.AfterFunc(ctx, func() { _ = conn.Close() }) // a reset stream cancels the call, from the first byte on
	defer stop()
	defer func() { _ = conn.Close() }()
	sent = true
	err = s.send(conn, call, files)
	closeAll(files)
	if err != nil {
		deny(KindUnavailable, "the box service refused the call")
		return
	}
	ev.Outcome, ev.Exit = s.relay(ctx, w, rc, r.Body, conn, grant, rewrite)
}

// open connects an admitted call to where it goes: its pipe, else the box service.
func (s *Server) open(ctx context.Context, grant Grant, verb wire.VerbName) (*wire.Conn, error) {
	pipe, ok := s.cfg.Pipes[verb]
	if !ok {
		return s.cfg.Core.Dial(ctx) //nolint:wrapcheck // the caller reports it
	}
	conn, err := pipe.Open(ctx, grant)
	if release, held := ctx.Value(slotsKey{}).(func()); held && err == nil {
		release() // the pipe's own limit holds it from here (REVIEW-1685 finding 5)
	}
	return conn, err //nolint:wrapcheck // ErrPipeBusy is matched by the caller
}

// admit forces origin, device and pin, runs the policy on that call with its own copy of the grant, and refuses a call whose
// policy changed what the transport checked: the origin, the device, the pin, or the descriptors the slot header binds in order.
func (s *Server) admit(ctx context.Context, grant Grant, call *wire.Call) error {
	// The transport, not the policy, forces origin, device and pin: no policy can forget them.
	call.Origin = wire.OriginServe
	if err := ForceScope(grant, call); err != nil {
		return err
	}
	device, pinned, fds := call.Device, call.Pinned, slices.Clone(call.FDs)
	view := grant
	view.Devices = slices.Clone(grant.Devices) // the authenticator may share its slices across requests
	view.Scopes = slices.Clone(grant.Scopes)
	if err := s.cfg.Policy.Admit(ctx, view, call); err != nil {
		return err //nolint:wrapcheck // the policy's sentinel decides the refusal kind
	}
	if call.Origin != wire.OriginServe || call.Device != device || call.Pinned != pinned || !slices.Equal(call.FDs, fds) {
		return errors.New("https: the policy changed the call's origin, device, pin or descriptors")
	}
	return nil
}

// send writes the call frame and its descriptors to the core within the stall limit.
func (s *Server) send(conn *wire.Conn, call *wire.Call, files []*os.File) error {
	if err := conn.SetWriteDeadline(time.Now().Add(s.cfg.Limits.Stall)); err != nil {
		return fmt.Errorf("https: %w", err)
	}
	if err := conn.Send(*call, files...); err != nil {
		return fmt.Errorf("https: send call: %w", err)
	}
	if err := conn.SetWriteDeadline(time.Time{}); err != nil {
		return fmt.Errorf("https: %w", err)
	}
	return nil
}

func sameSlots(fds []wire.FDSpec, slots []Slot) bool {
	if len(fds) != len(slots) {
		return false
	}
	for i := range fds {
		if fds[i].Name != slots[i].Name {
			return false
		}
	}
	return true
}

func (s *Server) openSlots(ctx context.Context, grant Grant, slots []Slot) ([]*os.File, error) {
	for _, slot := range slots {
		if !s.usable(grant, slot.Blob) { // not this token's: as good as unknown (REVIEW-1671 finding 1)
			return nil, fmt.Errorf("slot %s: %w", slot.Name, ErrBlobMissing)
		}
	}
	files := make([]*os.File, 0, len(slots))
	for _, slot := range slots {
		f, err := s.cfg.Blobs.Open(ctx, slot.Blob)
		if err != nil {
			closeAll(files)
			return nil, fmt.Errorf("slot %s: %w", slot.Name, err)
		}
		files = append(files, f)
	}
	return files, nil
}

func closeAll(files []*os.File) {
	for _, f := range files {
		_ = f.Close()
	}
}

// stream writes response frames. Every write carries the stall deadline, cleared once it completes, so a peer that stops
// reading frees the stream while an idle one between frames is left alone.
type stream struct {
	ctx   context.Context //nolint:containedctx // the request's own context, the stream lives no longer than it
	w     io.Writer
	rc    *http.ResponseController
	stall time.Duration
}

func (o *stream) write(b []byte) error {
	if err := o.rc.SetWriteDeadline(time.Now().Add(o.stall)); err != nil {
		return fmt.Errorf("https: %w", err)
	}
	if err := context.Cause(o.ctx); err != nil { // after the deadline: a revoke that wakes this write cannot be undone by it
		return fmt.Errorf("https: %w", err)
	}
	if _, err := o.w.Write(b); err != nil {
		return fmt.Errorf("https: write: %w", err)
	}
	if err := o.rc.Flush(); err != nil {
		return fmt.Errorf("https: flush: %w", err)
	}
	if err := o.rc.SetWriteDeadline(time.Time{}); err != nil {
		return fmt.Errorf("https: %w", err)
	}
	return nil
}

// relay copies client frames to the core and core frames to the response until the exit frame. A failure after the
// response started ends the stream without an exit frame, which the client always reports as an error. On return the
// request body and the core connection are closed and the client pump has stopped.
func (s *Server) relay(ctx context.Context, w http.ResponseWriter, rc *http.ResponseController, body io.ReadCloser,
	conn *wire.Conn, grant Grant, rewrite func(*wire.Exit),
) (outcome string, code int) {
	out := &stream{ctx: ctx, w: w, rc: rc, stall: s.cfg.Limits.Stall}
	w.Header().Set("Content-Type", frames)
	w.WriteHeader(http.StatusOK)
	if err := out.write(nil); err != nil {
		return cutOutcome(ctx), 0 // the client sees a stream without an exit, which it reports as an error
	}
	pumped := make(chan struct{})
	go func() {
		defer close(pumped)
		pumpClient(ctx, body, conn)
	}()
	var announced []Digest
	defer func() {
		_ = body.Close()
		_ = conn.Close()
		<-pumped
		s.endAnnounced(grant, announced)
	}()
	for {
		frame, fds, err := conn.Recv()
		if err != nil {
			s.cfg.Log.WarnContext(ctx, "core stream ended", "token", grant.Name, "err", err)
			return cutOutcome(ctx), 0
		}
		if a, isArtifact := frame.(wire.Artifact); isArtifact && a.Out != "" {
			d, perr := ParseDigest(a.Out)
			if perr != nil {
				closeAll(fds)
				s.cfg.Log.WarnContext(ctx, "core announced a malformed output", "token", grant.Name, "err", perr)
				return cutOutcome(ctx), 0
			}
			if aerr := s.announce(grant, d); aerr != nil { // before the frame goes out: the client fetches only after it
				// Not offered: the call goes on and its exit code reaches the client, with a note saying why.
				closeAll(fds)
				note := "frostline: output " + string(a.Name) + " was not offered: " + aerr.Error() + "\n"
				if b, eerr := wire.AppendFrame(nil, wire.Err{B64: []byte(note)}); eerr == nil {
					_ = out.write(b)
				}
				continue
			}
			announced = append(announced, d)
		}
		if exit, isExit := frame.(wire.Exit); isExit && rewrite != nil {
			rewrite(&exit)
			frame = exit
		}
		err = s.forward(ctx, out, frame, fds)
		closeAll(fds)
		if err != nil {
			s.cfg.Log.WarnContext(ctx, "client stream failed", "token", grant.Name, "err", err)
			return cutOutcome(ctx), 0
		}
		if exit, done := frame.(wire.Exit); done {
			return "exit", exit.Code
		}
	}
}

// cutOutcome names why a stream ended without an exit frame.
func cutOutcome(ctx context.Context) string {
	if errors.Is(context.Cause(ctx), errRevoked) {
		return "revoked"
	}
	return "stream_failed"
}

// pumpClient forwards stdin, stdin_eof and cancel frames. A malformed frame or a send failure closes the core connection,
// which cancels the call. It returns when the body or the connection is closed. A core that takes no more has ended the call: what it said
// before, the exit code last, may still lie unread in the connection, and closing it would drop that (relay reads on to the end).
func pumpClient(ctx context.Context, body io.Reader, conn *wire.Conn) {
	for ctx.Err() == nil {
		frame, err := wire.ReadFrame(body, wire.FromClient, false)
		if err != nil {
			if !errors.Is(err, io.EOF) {
				_ = conn.Close()
			}
			return
		}
		if err := conn.Send(frame); err != nil {
			if !errors.Is(err, syscall.EPIPE) && !errors.Is(err, syscall.ECONNRESET) { // (a reset: it went away during this write)
				_ = conn.Close()
			}
			return
		}
	}
}

func (s *Server) forward(ctx context.Context, out *stream, frame wire.Frame, fds []*os.File) error {
	artifact, isArtifact := frame.(wire.Artifact)
	var src *os.File
	if isArtifact && artifact.Out != "" {
		// Parked in the member's blob store by the core: the frame goes on as it is, and the client fetches the blob with
		// GET /v2/out after the call. Nothing is streamed inside this call.
		buf, err := wire.AppendFrame(nil, frame)
		if err != nil {
			return fmt.Errorf("https: encode: %w", err)
		}
		return out.write(buf)
	}
	if isArtifact {
		if len(fds) != 1 {
			return errors.New("https: an artifact arrived without its descriptor")
		}
		src = fds[0]
		if artifact.Size > MaxInlineArtifact {
			// Say why before the stream ends without an exit, so the caller does not see a bare network failure.
			note := fmt.Sprintf("frostline: artifact %s is %d bytes, over the 4 MiB inline limit of a remote call\n", artifact.Name,
				artifact.Size)
			if b, err := wire.AppendFrame(nil, wire.Err{B64: []byte(note)}); err == nil {
				_ = out.write(b)
			}
			return fmt.Errorf("https: artifact %s is %d bytes, over the inline limit", artifact.Name, artifact.Size)
		}
	}
	buf, err := wire.AppendFrame(nil, frame)
	if err != nil {
		return fmt.Errorf("https: encode: %w", err)
	}
	if err := out.write(buf); err != nil {
		return err
	}
	if !isArtifact {
		return nil
	}
	return writeChunks(ctx, out, src, artifact.Size, s.cfg.Limits.Stall)
}

// writeChunks sends exactly size bytes of src as chunk frames, then requires a clean end of file. A source that is
// shorter, longer, fails, or makes no progress within stall fails the stream; so does the end of ctx.
func writeChunks(ctx context.Context, out *stream, src *os.File, size int64, stall time.Duration) error {
	f, err := pollable(src)
	if err != nil {
		return err
	}
	defer func() { _ = f.Close() }()
	stop := context.AfterFunc(ctx, func() { _ = f.SetReadDeadline(time.Unix(1, 0)) })
	defer stop()
	read := func(b []byte) (int, error) {
		if derr := f.SetReadDeadline(time.Now().Add(stall)); derr != nil && !errors.Is(derr, os.ErrNoDeadline) {
			return 0, derr //nolint:wrapcheck // wrapped by the caller
		}
		if ctx.Err() != nil { // the AfterFunc may have run before the deadline above replaced its own
			return 0, fmt.Errorf("https: %w", ctx.Err())
		}
		return f.Read(b) //nolint:wrapcheck // wrapped by the caller
	}
	buf := make([]byte, min(size, maxChunk))
	for left := size; left > 0; {
		n := int(min(left, maxChunk))
		for got := 0; got < n; {
			m, rerr := read(buf[got:n])
			got += m
			if rerr != nil && got < n {
				return fmt.Errorf("https: artifact shorter than announced: %w", rerr)
			}
		}
		chunk, cerr := wire.AppendFrame(nil, wire.Chunk{B64: buf[:n]})
		if cerr != nil {
			return fmt.Errorf("https: encode chunk: %w", cerr)
		}
		if werr := out.write(chunk); werr != nil {
			return werr
		}
		left -= int64(n)
	}
	var probe [1]byte
	n, err := read(probe[:])
	switch {
	case n != 0:
		return errors.New("https: artifact longer than announced")
	case errors.Is(err, io.EOF):
		return nil
	case err == nil:
		return errors.New("https: artifact descriptor returned no data and no end of file")
	default:
		return fmt.Errorf("https: artifact did not end: %w", err)
	}
}

// pollable returns a non-blocking duplicate of f registered with the runtime poller, so a read of a pipe honours read
// deadlines. A regular file cannot be polled; its reads do not block and deadlines report os.ErrNoDeadline.
func pollable(f *os.File) (*os.File, error) {
	raw, err := f.SyscallConn()
	if err != nil {
		return nil, fmt.Errorf("https: artifact descriptor: %w", err)
	}
	fd, derr := -1, error(nil)
	if err := raw.Control(func(old uintptr) {
		syscall.ForkLock.RLock() // no child may inherit the duplicate before it is close-on-exec
		defer syscall.ForkLock.RUnlock()
		fd, derr = syscall.Dup(int(old)) //nolint:gosec // G115: a descriptor fits in an int
		if derr == nil {
			syscall.CloseOnExec(fd)
		}
	}); err != nil {
		return nil, fmt.Errorf("https: artifact descriptor: %w", err)
	}
	if derr != nil {
		return nil, fmt.Errorf("https: artifact descriptor: %w", derr)
	}
	if err := syscall.SetNonblock(fd, true); err != nil {
		_ = syscall.Close(fd)
		return nil, fmt.Errorf("https: artifact descriptor: %w", err)
	}
	return os.NewFile(uintptr(fd), f.Name()), nil //nolint:gosec // G115: a valid descriptor is non-negative
}

// blobReq is the audit state of one blob request (REVIEW-1666 item 2): token, sha, range, bytes and outcome go to the same
// Auditor as a call, when the handler returns.
type blobReq struct {
	started time.Time
	w       http.ResponseWriter
	s       *Server
	ev      Event
}

func (s *Server) audited(route string, grant Grant, w http.ResponseWriter) *blobReq {
	return &blobReq{s: s, w: w, started: time.Now(), ev: Event{Token: grant.Name, Route: route, Outcome: "refused:" + string(KindProtocol)}}
}

// deny refuses the request and records the refusal's kind.
func (b *blobReq) deny(k Kind, message string) {
	b.ev.Outcome = "refused:" + string(k)
	refuse(b.w, k, message)
}

// finish records the event. Handlers defer it.
func (b *blobReq) finish() {
	if b.s.cfg.Audit != nil {
		b.ev.At, b.ev.Elapsed = b.started, time.Since(b.started)
		b.s.cfg.Audit.Record(&b.ev)
	}
}

func (s *Server) blobStat(w http.ResponseWriter, r *http.Request, grant Grant) {
	a := s.audited("blob_head", grant, w)
	defer a.finish()
	d, err := ParseDigest(r.PathValue("digest"))
	if err != nil {
		a.deny(KindProtocol, err.Error())
		return
	}
	a.ev.Sha = d.String()
	if mine := s.uploadState(grant, d); !mine.usable && !mine.partial {
		// Not this token's blob (or not yet): the box answers "missing" whatever it holds, so a token learns nothing of the
		// member's other tokens. An upload of this token's that is only being proven reports how far it got.
		blobHeaders(w, BlobState{Offset: mine.off, Size: mine.total})
		a.ev.Outcome = "ok"
		w.WriteHeader(http.StatusOK)
		return
	}
	st, err := s.cfg.Blobs.Stat(r.Context(), d)
	if err != nil {
		var refused *BlobError
		if errors.As(err, &refused) {
			a.deny(BlobRefusalKind(refused.Refusal), refused.Message)
			return
		}
		if errors.Is(err, ErrScope) {
			a.deny(KindScope, "the box refused this account the blob store")
			return
		}
		s.cfg.Log.ErrorContext(r.Context(), "blob stat failed", "err", err)
		a.deny(KindUnavailable, "the blob store failed")
		return
	}
	blobHeaders(w, st)
	a.ev.Outcome = "ok"
	w.WriteHeader(http.StatusOK)
}

// bodyReader bounds an upload body by progress: each read that brings bytes moves the read deadline to idle from now,
// never past the overall cap. A slow link that keeps sending is fine; a silent one is cut off. It remembers why the body
// failed, so a stalled or short upload is told apart from a store failure.
//
// The store may go on reading after Write returns (the core client's stdin pump is not joined), but nothing may touch the
// request or its ResponseController after the handler returns. So the handler calls stop when Write returns: later reads
// fail at once, a blocked read is woken by an immediate deadline, and stop waits for any read in progress
// (REVIEW-1599-r1 S1).
type bodyReader struct {
	ctx      context.Context //nolint:containedctx // the request's own context
	r        io.Reader
	err      error
	rc       *http.ResponseController
	extended time.Time
	cap      time.Time
	reading  sync.WaitGroup
	idle     time.Duration
	mu       sync.Mutex
	stopped  bool
}

// errBodyStopped is what a read after stop returns.
var errBodyStopped = errors.New("https: the upload request has ended")

func (b *bodyReader) Read(p []byte) (int, error) {
	b.mu.Lock()
	if b.stopped {
		b.mu.Unlock()
		return 0, errBodyStopped
	}
	if err := context.Cause(b.ctx); err != nil { // a revoked token reads no more
		b.mu.Unlock()
		return 0, err //nolint:wrapcheck // the request's own cancellation
	}
	b.reading.Add(1)
	b.mu.Unlock()
	defer b.reading.Done()
	n, err := b.r.Read(p)
	b.mu.Lock()
	defer b.mu.Unlock()
	if n > 0 && !b.stopped {
		if now := time.Now(); now.Sub(b.extended) >= b.idle/4 { // a deadline per read would cost a round trip each
			b.extended = now
			if derr := b.rc.SetReadDeadline(earlier(now.Add(b.idle), b.cap)); derr != nil && err == nil {
				err = derr
			}
		}
	}
	if err != nil && !errors.Is(err, io.EOF) && b.err == nil && !b.stopped { // a read stop woke is not the client's fault
		b.err = err
	}
	return n, err //nolint:wrapcheck // a reader passes its source's errors through
}

// stop ends reading: it wakes a blocked read and returns once no read is in progress. The handler then owns the request
// and its controller again. It returns the first read error the store saw.
func (b *bodyReader) stop() error {
	b.mu.Lock()
	b.stopped = true
	b.mu.Unlock()
	_ = b.rc.SetReadDeadline(time.Now()) // wakes a read blocked on the request body
	b.reading.Wait()
	b.mu.Lock()
	defer b.mu.Unlock()
	return b.err
}

// endReason says what ended an upload body early: this box's limit on the whole body (total), its no-progress limit, or the
// stream ending beneath it (the client or the link). The read deadline is the earlier of the two limits, so a deadline at or
// past the whole-body cap is that cap even while data was still arriving.
func (b *bodyReader) endReason(err error, total time.Duration) string {
	switch {
	case !errors.Is(err, os.ErrDeadlineExceeded):
		return "the stream ended before the body did"
	case !time.Now().Before(b.cap):
		return "the body took longer than " + total.String()
	default:
		return "no data for " + b.idle.String()
	}
}

func earlier(a, b time.Time) time.Time {
	if a.Before(b) {
		return a
	}
	return b
}

func (s *Server) blobPut(w http.ResponseWriter, r *http.Request, grant Grant) {
	a := s.audited("blob_put", grant, w)
	defer a.finish()
	d, err := ParseDigest(r.PathValue("digest"))
	if err != nil {
		a.deny(KindProtocol, err.Error())
		return
	}
	a.ev.Sha = d.String()
	a.ev.Range = r.Header.Get("Content-Range")
	var start, end, total int64
	if v := r.Header.Get("Content-Range"); v == "bytes */0" {
		start, end, total = 0, -1, 0
	} else if start, end, total, err = contentRange(v); err != nil {
		a.deny(KindProtocol, err.Error())
		return
	}
	n := end - start + 1
	onWire, err := uploadBodySize(r, n)
	if err != nil {
		a.deny(KindProtocol, err.Error())
		return
	}
	rc := http.NewResponseController(w)
	now := time.Now()
	body := &bodyReader{ctx: r.Context(), r: http.MaxBytesReader(w, r.Body, onWire), rc: rc, idle: s.cfg.Limits.Body, extended: now,
		cap: now.Add(s.cfg.Limits.BodyCap)}
	var src io.Reader = body
	var decoded *decoder
	if r.Header.Get("Content-Encoding") == encodingGzip {
		decoded = &decoder{src: body, remaining: n}
		src = decoded
	}
	if err = rc.SetReadDeadline(earlier(now.Add(s.cfg.Limits.Body), body.cap)); err != nil {
		a.deny(KindProtocol, "the transport cannot bound the upload body")
		return
	}
	st, err := s.putBlob(r.Context(), grant, d, total, start, src, n)
	bodyErr := body.stop()
	var refused *BlobError
	if derr := rc.SetReadDeadline(time.Time{}); derr != nil && err == nil {
		err = derr
	}
	switch {
	case errors.Is(err, ErrDigestMismatch):
		a.deny(KindBlobMismatch, err.Error())
		return
	case errors.Is(err, ErrBlobRange):
		a.deny(KindBlobRange, err.Error())
		return
	case errors.Is(err, errHoldsFull):
		a.deny(KindLimit, err.Error())
		return
	case err != nil && bodyErr == nil && decoded != nil && decoded.failure() != nil:
		// The bytes arrived but are not the gzip stream of exactly the Content-Range span: the client is wrong, not the link.
		a.deny(KindProtocol, decoded.failure().Error())
		return
	case err != nil && bodyErr != nil:
		// Retryable: the store may keep a durable prefix, and the client re-reads the state and continues from it.
		a.deny(KindUnavailable, "the upload body stalled or ended early ("+body.endReason(bodyErr, s.cfg.Limits.BodyCap)+")")
		return
	case errors.As(err, &refused):
		a.deny(BlobRefusalKind(refused.Refusal), refused.Message)
		return
	case errors.Is(err, ErrScope):
		a.deny(KindScope, "the box refused this account the blob store")
		return
	case err != nil:
		s.cfg.Log.ErrorContext(r.Context(), "blob write failed", "err", err)
		a.deny(KindUnavailable, "the blob store failed")
		return
	}
	blobHeaders(w, st)
	a.ev.Outcome, a.ev.Bytes = "ok", n
	w.WriteHeader(http.StatusOK)
}

// Blob states on the wire.
const (
	stateAbsent    = "absent"
	statePartial   = "partial"
	stateCommitted = "committed"
)

func blobHeaders(w http.ResponseWriter, st BlobState) {
	state := stateAbsent
	switch {
	case st.Committed:
		state = stateCommitted
	case st.Size > 0 || st.Offset > 0:
		state = statePartial
	}
	w.Header().Set(HeaderBlob, state)
	w.Header().Set(HeaderOffset, strconv.FormatInt(st.Offset, 10))
	w.Header().Set(HeaderSize, strconv.FormatInt(st.Size, 10))
}

type refusal struct {
	Error   Kind   `json:"error"`
	Message string `json:"message"`
}

func status(k Kind) int {
	switch k {
	case KindAuth:
		return http.StatusUnauthorized
	case KindClientUpdate, KindDuplicate:
		return http.StatusConflict
	case KindScope:
		return http.StatusForbidden
	case KindLimit:
		return http.StatusTooManyRequests
	case KindProtocol:
		return http.StatusBadRequest
	case KindBlobMissing, KindBlobMismatch, KindBlobRange:
		return http.StatusUnprocessableEntity
	case KindSpace:
		return http.StatusInsufficientStorage
	case KindUnavailable:
		return http.StatusServiceUnavailable
	case KindNotFound:
		return http.StatusNotFound
	}
	return http.StatusInternalServerError
}

func refuse(w http.ResponseWriter, k Kind, message string) {
	writeRefusal(w, refusal{Error: k, Message: message})
}

// refuseUpdate names the client's target and the digest the kit pins for it, in headers, so a HEAD carries them too.
func refuseUpdate(w http.ResponseWriter, target Target, want Digest) {
	if validTarget(string(target)) {
		w.Header().Set(HeaderUpdateTarget, string(target))
	}
	if want != (Digest{}) {
		w.Header().Set(HeaderUpdateWant, want.String())
	}
	writeRefusal(w, refusal{Error: KindClientUpdate, Message: "this client does not match the box's kit"})
}

// writeRefusal puts the kind in a header, which every method carries, and the message in a JSON body, which HEAD drops.
func writeRefusal(w http.ResponseWriter, r refusal) {
	body, _ := json.Marshal(r) //nolint:errchkjson // a struct of strings always encodes
	w.Header().Set(HeaderError, string(r.Error))
	w.Header().Set("Content-Type", "application/json")
	w.Header().Set("Content-Length", strconv.Itoa(len(body)))
	w.WriteHeader(status(r.Error))
	_, _ = w.Write(body)
}
