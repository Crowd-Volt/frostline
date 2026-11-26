package https

import (
	"container/list"
	"context"
	"net"
	"net/netip"
	"sync"
	"time"
)

// Connection limits (REVIEW-1684 finding 1; the Python serve's MAX_CONNECTIONS and PREAUTH_MAX, review 3 T1). The request
// caps in guard count requests, and a stranger never has to send one: it can hold a TLS connection for the idle timeout
// and, a few thousand times over, take every descriptor serve has. These limits act at accept, before any byte is read:
//
//   - Total connections are capped (default 1024); over it, a new connection is closed at once.
//   - One source address is capped (default 64), so one peer cannot fill the total alone.
//   - Connections that have not yet had a request authenticated are capped (default 256): a newer one evicts the oldest.
//   - An unauthenticated connection is closed after PreAuthWithin (default 10 s) whatever it does.
//
// A connection is authenticated from the moment guard admits one request on it. Authenticated connections keep the
// server's idle timeout.
const (
	defaultMaxConns      = 1024
	defaultPreAuthConns  = 256
	defaultConnsPerAddr  = 64
	defaultPreAuthWithin = 10 * time.Second
)

type connLimiter struct {
	pre     *list.List // *limConn awaiting authentication, oldest first
	byAddr  map[netip.Addr]int
	all     map[*limConn]struct{}
	max     int
	maxPre  int
	maxAddr int
	within  time.Duration
	mu      sync.Mutex
}

func newConnLimiter(l *Limits) *connLimiter {
	return &connLimiter{pre: list.New(), byAddr: make(map[netip.Addr]int), all: make(map[*limConn]struct{}),
		max: l.MaxConns, maxPre: l.PreAuthConns, maxAddr: l.ConnsPerAddr, within: l.PreAuthWithin}
}

// limConn is a counted connection. It leaves the counts exactly once, on Close.
type limConn struct {
	net.Conn
	lim   *connLimiter
	timer *time.Timer
	elem  *list.Element // nil once authenticated or closed
	addr  netip.Addr
	once  sync.Once
}

// Listener returns ln with the limits applied. A refused connection is closed before it is handed to the server.
func (s *Server) Listener(ln net.Listener) net.Listener {
	return &limListener{Listener: ln, lim: s.conns}
}

type limListener struct {
	net.Listener
	lim *connLimiter
}

func (l *limListener) Accept() (net.Conn, error) {
	for {
		c, err := l.Listener.Accept()
		if err != nil {
			return nil, err //nolint:wrapcheck // the listener's own error, which http.Server inspects
		}
		if lc := l.lim.admit(c); lc != nil {
			return lc, nil
		}
		_ = c.Close()
	}
}

func (c *connLimiter) admit(raw net.Conn) *limConn {
	addr := sourceKey(raw.RemoteAddr().String())
	c.mu.Lock()
	if len(c.all) >= c.max || c.byAddr[addr] >= c.maxAddr {
		c.mu.Unlock()
		return nil
	}
	lc := &limConn{Conn: raw, lim: c, addr: addr}
	c.all[lc] = struct{}{}
	c.byAddr[addr]++
	lc.elem = c.pre.PushBack(lc)
	var evict *limConn
	if c.pre.Len() > c.maxPre {
		evict = c.pre.Front().Value.(*limConn) //nolint:forcetypeassert // only *limConn is pushed
	}
	lc.timer = time.AfterFunc(c.within, func() { _ = lc.Close() })
	c.mu.Unlock()
	if evict != nil {
		_ = evict.Close()
	}
	return lc
}

// Close ends the connection and gives its slot back.
func (c *limConn) Close() error {
	err := c.Conn.Close()
	c.once.Do(func() {
		l := c.lim
		l.mu.Lock()
		defer l.mu.Unlock()
		if c.timer != nil {
			c.timer.Stop()
		}
		if c.elem != nil {
			l.pre.Remove(c.elem)
			c.elem = nil
		}
		delete(l.all, c)
		if l.byAddr[c.addr]--; l.byAddr[c.addr] <= 0 {
			delete(l.byAddr, c.addr)
		}
	})
	return err //nolint:wrapcheck // the connection's own error
}

// authenticated moves c out of the unauthenticated set and stops its clock.
func (c *connLimiter) authenticated(lc *limConn) {
	c.mu.Lock()
	defer c.mu.Unlock()
	if lc.elem != nil {
		c.pre.Remove(lc.elem)
		lc.elem = nil
		lc.timer.Stop()
	}
}

// markAuthed is called by guard when a request on ctx's connection passed authentication. A connection that did not come
// through Listener (a test's httptest server) is not counted, so there is nothing to mark.
func (s *Server) markAuthed(ctx context.Context) {
	c, _ := ctx.Value(connKey{}).(net.Conn)
	for c != nil {
		if lc, ok := c.(*limConn); ok {
			s.conns.authenticated(lc)
			return
		}
		u, ok := c.(interface{ NetConn() net.Conn }) // *tls.Conn wraps the counted connection
		if !ok {
			return
		}
		c = u.NetConn()
	}
}

// tailnet6 is Tailscale's IPv6 range: every node has its own /128 in it, and WireGuard ties a source address to its peer key,
// so a source there is one address. Every node shares the /64, so a /64 key would make the whole tailnet one source.
var tailnet6 = netip.MustParsePrefix("fd7a:115c:a1e0::/48")

// sourceKey is the address a per-source limit counts: an IPv4 address, a tailnet IPv6 address as it is, or another IPv6
// address by its /64 (a host holds a whole /64).
func sourceKey(remote string) netip.Addr {
	ap, err := netip.ParseAddrPort(remote)
	if err != nil {
		return netip.Addr{}
	}
	a := ap.Addr().Unmap()
	if a.Is6() && !tailnet6.Contains(a) {
		p, _ := a.Prefix(64)
		return p.Addr()
	}
	return a
}
