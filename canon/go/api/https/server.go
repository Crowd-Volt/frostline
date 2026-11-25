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
	"net/http"
	"os"
	"slices"
	"strconv"
	"strings"
	"sync"
	"syscall"
	"time"

	"frostline/api/wire"
)

// Limits bound concurrent requests and stalled streams. Zero values take the defaults.
type Limits struct {
	PerToken int           // concurrent requests of one token (default 8)
	Total    int           // concurrent requests of the server, counted before authentication (default 64)
	CallHead time.Duration // time to receive the call frame (default 10 s)
	Body     time.Duration // longest a PUT body may go without a byte arriving (default 30 s)
	// BodyCap is the longest one PUT body may take in all (default 15 min). A full 8 MiB request therefore needs about
	// 9.3 KB/s on average. Progress is seen per HTTP/2 DATA frame, which MaxReadFrameSize keeps at 16 KiB, so the
	// no-progress limit (Body) asks only for 16 KiB per ¾·Body, under 1 KB/s at the default.
	BodyCap time.Duration
	// Stall is the longest one write to the client or the core, or one read of an artifact descriptor, may go without
	// progress (default 30 s). A healthy stream may be idle between frames for as long as the call runs.
	Stall time.Duration
}

// Config is what a Server needs. Builds are the client binaries the box's kit pins: any other client is refused with
// client_update before its request is read. Builds must name at least one build unless Unpinned, which only tests set.
type Config struct {
	Auth     Authenticator
	Policy   Policy
	Blobs    BlobStore
	Core     Dialer
	Builds   map[Target]Digest
	Log      *slog.Logger
	Limits   Limits
	Unpinned bool
}

// Server serves the /v2 routes. It holds per-token and total request counts.
type Server struct {
	inUse map[TokenName]int
	cfg   Config
	total int
	mu    sync.Mutex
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
	for target, d := range cfg.Builds {
		if !validTarget(string(target)) || d == (Digest{}) {
			return nil, fmt.Errorf("%w: client build pin %q", ErrConfig, target)
		}
	}
	cfg.Builds = maps.Clone(cfg.Builds) // the caller may reuse its map; live requests read this copy only
	defaults := Limits{PerToken: 8, Total: 64, CallHead: 10 * time.Second, Body: 30 * time.Second, BodyCap: 15 * time.Minute,
		Stall: 30 * time.Second}
	if cfg.Limits.PerToken <= 0 {
		cfg.Limits.PerToken = defaults.PerToken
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
	return &Server{cfg: cfg, inUse: make(map[TokenName]int)}, nil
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
		ErrorLog:          slog.NewLogLogger(s.cfg.Log.Handler(), slog.LevelWarn),
	}
}

// serverHTTP2 is the HTTP/2 configuration of serve. Few streams per connection keep one unauthenticated connection from
// holding the total cap; small DATA frames let the body deadline see progress on a slow link (a client sends frames up to
// this size, and Go's default lets it send 512 KiB at once); pings and a write timeout let a dead peer go.
func serverHTTP2() *http.HTTP2Config {
	return &http.HTTP2Config{MaxConcurrentStreams: MaxStreams, MaxReadFrameSize: 16 << 10, SendPingTimeout: 30 * time.Second,
		PingTimeout: 15 * time.Second, WriteByteTimeout: 30 * time.Second}
}

// Handler routes /v2/call and /v2/blob/{sha256}. Every other path is not_found.
func (s *Server) Handler() http.Handler {
	mux := http.NewServeMux()
	mux.Handle("POST /v2/call", s.guard(s.call))
	mux.Handle("HEAD /v2/blob/{digest}", s.guard(s.blobStat))
	mux.Handle("PUT /v2/blob/{digest}", s.guard(s.blobPut))
	mux.HandleFunc("/", func(w http.ResponseWriter, _ *http.Request) {
		refuse(w, KindNotFound, "no such route")
	})
	return mux
}

type handler func(w http.ResponseWriter, r *http.Request, grant Grant)

// guard runs the checks every route shares, in this order: protocol, client build, total limit, token, token limit.
// The total limit comes before the token so unauthenticated requests cannot queue unbounded work in the token store.
func (s *Server) guard(next handler) http.Handler {
	return http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.ProtoMajor != 2 {
			refuse(w, KindProtocol, "HTTP/2 is required")
			return
		}
		var stale bool
		var build Build
		var want Digest
		if !s.cfg.Unpinned {
			var ok, pinned bool
			build, ok = parseBuild(r.Header.Get(HeaderClient))
			want, pinned = s.cfg.Builds[build.Target]
			stale = !ok || !pinned || subtle.ConstantTimeCompare(build.Digest[:], want[:]) != 1
		}
		if !s.acquireTotal() {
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
			refuseUpdate(w, build.Target, want)
			return
		}
		if err != nil {
			refuse(w, KindAuth, err.Error())
			return
		}
		if !s.acquireToken(grant.Name) {
			refuse(w, KindLimit, "too many concurrent requests for this token")
			return
		}
		defer s.releaseToken(grant.Name)
		next(w, r, grant)
	})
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

func (s *Server) releaseToken(name TokenName) {
	s.mu.Lock()
	defer s.mu.Unlock()
	if s.inUse[name]--; s.inUse[name] == 0 {
		delete(s.inUse, name)
	}
}

// ForceScope applies a token's device scope to a call: a pinned token's single device is filled in, and a device
// outside the token's list is refused. It never widens a call.
func ForceScope(grant Grant, call *wire.Call) error {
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
	if err := rc.SetReadDeadline(time.Now().Add(s.cfg.Limits.CallHead)); err != nil {
		refuse(w, KindProtocol, "the transport cannot bound the call frame")
		return
	}
	slots, err := parseSlots(r.Header.Get(HeaderSlots))
	if err != nil {
		refuse(w, KindProtocol, err.Error())
		return
	}
	frame, err := wire.ReadFrame(r.Body, wire.FromClient, true)
	if err != nil {
		refuse(w, KindProtocol, "the request must start with a call frame")
		return
	}
	decoded, ok := frame.(wire.Call)
	call := &decoded
	if !ok || !sameSlots(call.FDs, slots) {
		refuse(w, KindProtocol, "the call's descriptors and the slot header differ")
		return
	}
	if err = rc.SetReadDeadline(time.Time{}); err != nil {
		refuse(w, KindProtocol, "the transport cannot clear the read deadline")
		return
	}
	if err = s.admit(ctx, grant, call); err != nil {
		if errors.Is(err, ErrScope) {
			refuse(w, KindScope, err.Error())
		} else {
			s.cfg.Log.ErrorContext(ctx, "policy failed", "err", err)
			refuse(w, KindUnavailable, "the policy could not decide")
		}
		return
	}
	files, err := s.openSlots(ctx, slots)
	if err != nil {
		if errors.Is(err, ErrBlobMissing) {
			refuse(w, KindBlobMissing, err.Error())
		} else {
			s.cfg.Log.ErrorContext(ctx, "blob open failed", "err", err)
			refuse(w, KindUnavailable, "the blob store failed")
		}
		return
	}
	conn, err := s.cfg.Core.Dial(ctx)
	if err != nil {
		closeAll(files)
		s.cfg.Log.ErrorContext(ctx, "core unreachable", "err", err)
		refuse(w, KindUnavailable, "the box service is not answering")
		return
	}
	stop := context.AfterFunc(ctx, func() { _ = conn.Close() }) // a reset stream cancels the call, from the first byte on
	defer stop()
	defer func() { _ = conn.Close() }()
	err = s.send(conn, call, files)
	closeAll(files)
	if err != nil {
		refuse(w, KindUnavailable, "the box service refused the call")
		return
	}
	s.relay(ctx, w, rc, r.Body, conn, grant)
}

// admit forces origin and device, runs the policy on that call with its own copy of the grant, and refuses a call whose
// policy changed what the transport checked: the origin, the device, or the descriptors the slot header binds in order.
func (s *Server) admit(ctx context.Context, grant Grant, call *wire.Call) error {
	// The transport, not the policy, forces origin and device: no policy can forget them.
	call.Origin = wire.OriginServe
	if err := ForceScope(grant, call); err != nil {
		return err
	}
	device, fds := call.Device, slices.Clone(call.FDs)
	view := grant
	view.Devices = slices.Clone(grant.Devices) // the authenticator may share its slice across requests
	if err := s.cfg.Policy.Admit(ctx, view, call); err != nil {
		return err //nolint:wrapcheck // the policy's sentinel decides the refusal kind
	}
	if call.Origin != wire.OriginServe || call.Device != device || !slices.Equal(call.FDs, fds) {
		return errors.New("https: the policy changed the call's origin, device or descriptors")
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

func (s *Server) openSlots(ctx context.Context, slots []Slot) ([]*os.File, error) {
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
	w     io.Writer
	rc    *http.ResponseController
	stall time.Duration
}

func (o *stream) write(b []byte) error {
	if err := o.rc.SetWriteDeadline(time.Now().Add(o.stall)); err != nil {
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
	conn *wire.Conn, grant Grant,
) {
	out := &stream{w: w, rc: rc, stall: s.cfg.Limits.Stall}
	w.Header().Set("Content-Type", frames)
	w.WriteHeader(http.StatusOK)
	if err := out.write(nil); err != nil {
		return // the client sees a stream without an exit, which it reports as an error
	}
	pumped := make(chan struct{})
	go func() {
		defer close(pumped)
		pumpClient(ctx, body, conn)
	}()
	defer func() {
		_ = body.Close()
		_ = conn.Close()
		<-pumped
	}()
	for {
		frame, fds, err := conn.Recv()
		if err != nil {
			s.cfg.Log.WarnContext(ctx, "core stream ended", "token", grant.Name, "err", err)
			return
		}
		err = s.forward(ctx, out, frame, fds)
		closeAll(fds)
		if err != nil {
			s.cfg.Log.WarnContext(ctx, "client stream failed", "token", grant.Name, "err", err)
			return
		}
		if _, done := frame.(wire.Exit); done {
			return
		}
	}
}

// pumpClient forwards stdin, stdin_eof and cancel frames. A malformed frame or a send failure closes the core connection,
// which cancels the call. It returns when the body or the connection is closed.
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
			_ = conn.Close()
			return
		}
	}
}

func (s *Server) forward(ctx context.Context, out *stream, frame wire.Frame, fds []*os.File) error {
	artifact, isArtifact := frame.(wire.Artifact)
	var src *os.File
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

func (s *Server) blobStat(w http.ResponseWriter, r *http.Request, _ Grant) {
	d, err := ParseDigest(r.PathValue("digest"))
	if err != nil {
		refuse(w, KindProtocol, err.Error())
		return
	}
	st, err := s.cfg.Blobs.Stat(r.Context(), d)
	if err != nil {
		s.cfg.Log.ErrorContext(r.Context(), "blob stat failed", "err", err)
		refuse(w, KindUnavailable, "the blob store failed")
		return
	}
	blobHeaders(w, st)
	w.WriteHeader(http.StatusOK)
}

// bodyReader bounds an upload body by progress: each read that brings bytes moves the read deadline to idle from now,
// never past the overall cap. A slow link that keeps sending is fine; a silent one is cut off. It remembers why the body
// failed, so a stalled or short upload is told apart from a store failure.
type bodyReader struct {
	r        io.Reader
	err      error
	rc       *http.ResponseController
	extended time.Time
	cap      time.Time
	idle     time.Duration
}

func (b *bodyReader) Read(p []byte) (int, error) {
	n, err := b.r.Read(p)
	if n > 0 {
		if now := time.Now(); now.Sub(b.extended) >= b.idle/4 { // a deadline per read would cost a round trip each
			b.extended = now
			if derr := b.rc.SetReadDeadline(earlier(now.Add(b.idle), b.cap)); derr != nil && err == nil {
				err = derr
			}
		}
	}
	if err != nil && !errors.Is(err, io.EOF) {
		b.err = err
	}
	return n, err //nolint:wrapcheck // a reader passes its source's errors through
}

func earlier(a, b time.Time) time.Time {
	if a.Before(b) {
		return a
	}
	return b
}

func (s *Server) blobPut(w http.ResponseWriter, r *http.Request, _ Grant) {
	d, err := ParseDigest(r.PathValue("digest"))
	if err != nil {
		refuse(w, KindProtocol, err.Error())
		return
	}
	var start, end, total int64
	if v := r.Header.Get("Content-Range"); v == "bytes */0" {
		start, end, total = 0, -1, 0
	} else if start, end, total, err = contentRange(v); err != nil {
		refuse(w, KindProtocol, err.Error())
		return
	}
	n := end - start + 1
	if n > MaxBlobRequest || r.ContentLength != n {
		refuse(w, KindProtocol, "the body must be the Content-Range span, at most 8 MiB")
		return
	}
	rc := http.NewResponseController(w)
	now := time.Now()
	body := &bodyReader{r: http.MaxBytesReader(w, r.Body, n), rc: rc, idle: s.cfg.Limits.Body, extended: now,
		cap: now.Add(s.cfg.Limits.BodyCap)}
	if err = rc.SetReadDeadline(earlier(now.Add(s.cfg.Limits.Body), body.cap)); err != nil {
		refuse(w, KindProtocol, "the transport cannot bound the upload body")
		return
	}
	st, err := s.cfg.Blobs.Write(r.Context(), d, total, start, body)
	if derr := rc.SetReadDeadline(time.Time{}); derr != nil && err == nil {
		err = derr
	}
	switch {
	case errors.Is(err, ErrDigestMismatch):
		refuse(w, KindBlobMismatch, err.Error())
		return
	case errors.Is(err, ErrBlobRange):
		refuse(w, KindBlobRange, err.Error())
		return
	case err != nil && body.err != nil:
		// Retryable: the store may keep a durable prefix, and the client re-reads the state and continues from it.
		refuse(w, KindUnavailable, "the upload body stalled or ended early")
		return
	case err != nil:
		s.cfg.Log.ErrorContext(r.Context(), "blob write failed", "err", err)
		refuse(w, KindUnavailable, "the blob store failed")
		return
	}
	blobHeaders(w, st)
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
	case KindClientUpdate:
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
