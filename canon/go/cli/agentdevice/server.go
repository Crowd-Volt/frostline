package agentdevice

import (
	"context"
	"crypto/subtle"
	"errors"
	"io"
	"net"
	"net/http"
	"runtime"
	"strconv"
	"strings"
	"sync"
	"time"

	"frostline/domain/lazyre"
)

// ErrSecretLeaked is an admission refusal after which the launch ends: a process holding a connection carries the
// secret on its command line, where every account on the machine can read it.
var ErrSecretLeaked = errors.New("a client passed the secret on its command line, where any account can read it; " +
	"pass it through AGENT_DEVICE_DAEMON_AUTH_TOKEN (the `frostline agent-device -- CMD` form) or --remote-config")

// Admitter decides whether the process at the other end of conn may talk to the adapter. It runs when the connection is
// accepted, before a byte is read, and again for every request on it. ErrSecretLeaked ends the launch.
type Admitter func(conn net.Conn, secret string) error

const (
	maxBody         = 1 << 20
	maxHeaderBytes  = 16 << 10
	headerTimeout   = 3 * time.Second
	readTimeout     = 30 * time.Second
	idleTimeout     = 2 * time.Minute
	commandTimeout  = 10 * time.Minute
	protocolVersion = 3
)

type connKey struct{}

// server is the HTTP face of an Adapter.
type server struct {
	adapter  *Adapter
	admit    Admitter
	refused  func(error)
	secret   string
	host     string // 127.0.0.1:PORT, the only Host accepted
	instance string
	version  string
}

func (s *server) httpServer() *http.Server {
	return &http.Server{Handler: s, MaxHeaderBytes: maxHeaderBytes, ReadHeaderTimeout: headerTimeout, ReadTimeout: readTimeout,
		IdleTimeout: idleTimeout, ErrorLog: nil,
		ConnContext: func(ctx context.Context, c net.Conn) context.Context { return context.WithValue(ctx, connKey{}, c) }}
}

// maxConns caps the connections open or being admitted at once (A4).
const maxConns = 16

// Listener hands each accepted connection on unread, holding one of maxConns slots until it closes. Admission runs in
// the connection's own goroutine at its first read or write (admittedConn), never in the accept loop, so a refused process
// that connects in a loop costs that loop no /proc scan and can hold at most the slots its connections occupy.
type Listener struct {
	net.Listener
	admit   Admitter
	refused func(error)
	slots   chan struct{}
	secret  string
}

func newAdmitListener(l net.Listener, admit Admitter, secret string, refused func(error)) *Listener {
	return &Listener{Listener: l, admit: admit, refused: refused, secret: secret, slots: make(chan struct{}, maxConns)}
}

// Accept returns the next connection, to be admitted at its first read or write; it waits while maxConns are open.
func (l *Listener) Accept() (net.Conn, error) {
	l.slots <- struct{}{} // at the cap, new connections wait in the kernel's backlog
	c, err := l.Listener.Accept()
	if err != nil {
		<-l.slots
		return nil, err
	}
	return &admittedConn{Conn: c, l: l}, nil
}

// admittedConn is a connection that is admitted before its first byte is read or written. A refused one returns errRefused
// from every Read and Write, so the HTTP server closes it without serving a byte.
type admittedConn struct {
	net.Conn
	err    error
	l      *Listener
	admit  sync.Once
	closed sync.Once
}

var errRefused = errors.New("the connection was refused")

func (c *admittedConn) admitted() error {
	c.admit.Do(func() {
		if err := c.l.admit(c.Conn, c.l.secret); err != nil {
			c.l.refused(err) // recorded before the close, so a refused peer's EOF never precedes the record
			c.err = errRefused
		}
	})
	return c.err
}

func (c *admittedConn) Read(b []byte) (int, error) {
	if err := c.admitted(); err != nil {
		return 0, err
	}
	return c.Conn.Read(b)
}

func (c *admittedConn) Write(b []byte) (int, error) {
	if err := c.admitted(); err != nil {
		return 0, err
	}
	return c.Conn.Write(b)
}

func (c *admittedConn) Close() error {
	c.closed.Do(func() { <-c.l.slots })
	return c.Conn.Close()
}

// printf says a line made from a format and its arguments.
type printf func(format string, args ...any)

// RefusalLog says each refusal at most once a second, with a count of the ones it held back, so a process that connects in
// a loop cannot flood the person's terminal.
type RefusalLog struct {
	last    time.Time
	say     printf
	mu      sync.Mutex
	skipped int
}

// Refused says err, or counts it when a refusal was said less than a second before now.
func (r *RefusalLog) Refused(now time.Time, err error) {
	r.mu.Lock()
	defer r.mu.Unlock()
	if !r.last.IsZero() && now.Sub(r.last) < time.Second {
		r.skipped++
		return
	}
	if r.skipped > 0 {
		r.say("%v (and %d more refusals in the last second)", err, r.skipped)
	} else {
		r.say("%v", err)
	}
	r.last, r.skipped = now, 0
}

func refuseHTTP(w http.ResponseWriter, status int, message string) {
	w.Header().Set("Connection", "close")
	writeJSON(w, status, map[string]any{"ok": false, "error": message})
}

var artifactPath = lazyre.New(`^/artifacts/([0-9a-f]{32})$`)

func (s *server) ServeHTTP(w http.ResponseWriter, r *http.Request) {
	conn, _ := r.Context().Value(connKey{}).(net.Conn)
	if conn == nil {
		refuseHTTP(w, http.StatusForbidden, "this process may not use the adapter")
		return
	}
	if err := s.admit(conn, s.secret); err != nil { // again per request: the holders of a kept-alive connection can change
		s.refused(err)
		refuseHTTP(w, http.StatusForbidden, "this process may not use the adapter")
		return
	}
	if r.Header.Get("Origin") != "" || hasSecFetch(r.Header) {
		refuseHTTP(w, http.StatusForbidden, "browser requests are refused")
		return
	}
	if r.Host != s.host {
		message := "use the URL this adapter wrote: http://" + s.host
		refuseHTTP(w, http.StatusMisdirectedRequest, message)
		return
	}
	if len(r.TransferEncoding) > 0 {
		refuseHTTP(w, http.StatusLengthRequired, "chunked requests are refused; send Content-Length")
		return
	}
	if !s.authorized(r.Header) {
		w.Header().Set("Connection", "close")
		rpcFailure(w, nil, &rpcError{Code: codeUnauthorized, Message: "the adapter's secret is required"})
		return
	}
	if instance := r.Header.Get("x-agent-device-instance"); instance != "" && instance != s.instance {
		w.Header().Set("x-agent-device-instance-mismatch", "true")
		refuseHTTP(w, http.StatusConflict, "this adapter is another instance; reconnect")
		return
	}
	switch {
	case r.URL.Path == "/health" && r.Method == http.MethodGet:
		writeJSON(w, http.StatusOK, s.health())
	case (r.URL.Path == "/rpc" || r.URL.Path == "/rpc/checked") && r.Method == http.MethodPost:
		if r.URL.Path == "/rpc/checked" {
			if refusal := protocolRefusal(r.Header.Get("x-agent-device-rpc-protocol")); refusal != "" {
				w.Header().Set("x-agent-device-refusal", refusal)
				refuseHTTP(w, http.StatusConflict, "this adapter speaks rpc protocol "+strconv.Itoa(protocolVersion))
				return
			}
		}
		s.rpc(w, r)
	case artifactPath.MatchString(r.URL.Path) && r.Method == http.MethodGet:
		data, ok := s.adapter.artifacts.take(artifactPath.FindStringSubmatch(r.URL.Path)[1])
		if !ok {
			http.NotFound(w, r)
			return
		}
		w.Header().Set("Content-Type", "image/png")
		w.Header().Set("Cache-Control", "no-store")
		w.Header().Set("Content-Length", strconv.Itoa(len(data)))
		_, _ = w.Write(data)
	default: // /upload*, /sessions/*/diagnostics and everything else
		http.NotFound(w, r)
	}
}

func hasSecFetch(h http.Header) bool {
	for name := range h {
		if strings.HasPrefix(strings.ToLower(name), "sec-fetch-") {
			return true
		}
	}
	return false
}

func protocolRefusal(value string) string {
	switch value {
	case "":
		return "protocol-missing"
	case strconv.Itoa(protocolVersion):
		return ""
	}
	return "protocol-mismatch"
}

// authorized checks the secret in Authorization: Bearer and x-agent-device-token; every one sent must match.
func (s *server) authorized(h http.Header) bool {
	var sent []string
	if auth := h.Get("Authorization"); auth != "" {
		token, ok := strings.CutPrefix(auth, "Bearer ")
		if !ok {
			return false
		}
		sent = append(sent, token)
	}
	if token := h.Get("x-agent-device-token"); token != "" {
		sent = append(sent, token)
	}
	if len(sent) == 0 || len(h.Values("Authorization")) > 1 || len(h.Values("x-agent-device-token")) > 1 {
		return false
	}
	for _, token := range sent {
		if subtle.ConstantTimeCompare([]byte(token), []byte(s.secret)) != 1 {
			return false
		}
	}
	return true
}

func (s *server) health() map[string]any {
	arch := runtime.GOARCH
	if arch == "amd64" {
		arch = "x64"
	}
	return map[string]any{"ok": true, "service": "agent-device-daemon", "version": s.version, "rpcProtocolVersion": protocolVersion,
		"instanceId": s.instance, "hostArch": arch, "capabilities": []string{}}
}

func (s *server) rpc(w http.ResponseWriter, r *http.Request) {
	if r.ContentLength <= 0 || r.ContentLength > maxBody {
		refuseHTTP(w, http.StatusRequestEntityTooLarge, "the request body must be 1 byte to 1 MiB with Content-Length")
		return
	}
	body, err := io.ReadAll(io.LimitReader(r.Body, maxBody+1))
	if err != nil || int64(len(body)) != r.ContentLength {
		refuseHTTP(w, http.StatusBadRequest, "the request body did not match its Content-Length")
		return
	}
	req, refused := decodeRequest(body)
	if refused != nil {
		rpcFailure(w, req.ID, refused)
		return
	}
	ctx, cancel := context.WithTimeout(r.Context(), commandTimeout)
	defer cancel()
	var data any
	switch req.Method {
	case "agent_device.command", "agent-device.command":
		params, refused := decodeCommand(req.Params)
		if refused != nil {
			rpcFailure(w, req.ID, refused)
			return
		}
		data, err = s.adapter.command(ctx, &params, r.Header.Get("x-agent-device-lease-id"))
	case "agent_device.lease.allocate", "agent-device.lease.allocate":
		data, err = s.adapter.leaseCall("allocate", req.Params)
	case "agent_device.lease.heartbeat", "agent-device.lease.heartbeat":
		data, err = s.adapter.leaseCall("heartbeat", req.Params)
	case "agent_device.lease.release", "agent-device.lease.release":
		data, err = s.adapter.leaseCall("release", req.Params)
	default:
		if refusedMethods[req.Method] {
			err = &rpcError{Code: codeUnsupported, Message: req.Method + " is refused: frostline agent-device never takes a path or build from a request"}
		} else {
			err = unsupported("the method " + strconv.Quote(clip(req.Method, 64)))
		}
	}
	if err != nil {
		rpcFailure(w, req.ID, err)
		return
	}
	rpcResult(w, req.ID, data)
}

// AdmitListener is the admission this adapter's listener gives, for another loopback server of the front (cli/devicehub):
// at most maxConns connections, each admitted before its first byte, a refused one closed unserved.
func AdmitListener(l net.Listener, admit Admitter, secret string, refused func(error)) *Listener {
	return newAdmitListener(l, admit, secret, refused)
}

// NewRefusalLog is a RefusalLog that says through say, for another loopback server of the front (cli/devicehub).
func NewRefusalLog(say printf) *RefusalLog { return &RefusalLog{say: say} }
