// Command edge stands between a browser and the canvas server (review/live/live.py), on the machine whose socket reaches the
// browser. It passes every request and reply through as it is (but for Host and the trust mark, guard.go), except the one
// stream: it reads that as fast as the server sends it, keeps the newest picture of each device only, and gives the browser what
// its link can carry (sender.go, tiles.go).
//
// Why here and not in live.py: a forward (ssh -L) accepts megabytes of old pictures on behalf of a browser that takes a few
// kilobytes a second, so live.py never learns it is behind. The last hop knows: its own socket says what is still unsent.
//
// It judges no request's token: the canvas server does, for every request, as before. What it judges itself is where a request
// may come from: it listens on loopback (a tailnet address only when asked), answers only a Host header naming it (guard.go),
// and gives the canvas server the canvas server's own name as Host.
//
// With -token-file (the account's host token, the file live.py reads) it vouches for the Host a page's GET /v1/proof named, so
// the canvas server proves its token for that Host and not for its own address, and it proves every connection it opens to the
// canvas server before it sends anything on it (front.go). It sends that token nowhere. Without -token-file a page's proof
// through the edge fails, and the page sends its token nowhere. The file is read once, at start: after a new token, restart it.
package main

import (
	"bufio"
	"bytes"
	"context"
	"errors"
	"flag"
	"fmt"
	"io"
	"log"
	"net"
	"net/textproto"
	"os"
	"os/signal"
	"strconv"
	"strings"
	"sync"
	"syscall"
	"time"
)

const (
	// a packet that went unanswered goes again at least this often. Linux doubles the wait after each loss in a row, up to two
	// minutes: on a 270 ms link losing 20 % each way the edge's connections waited 8 to 30 s between tries (MEASURED 12-19, ss
	// backoff 5 and 6), and a CanvasKit piece or a page's pictures stood still for that long
	rtoMax         = time.Second
	maxConns       = 256
	trustedMost    = maxConns - 64 // trusted connections in all: the rest is room for new pages
	trustedOfToken = 96            // of one token: its pages' sockets (maxOfToken), streams and fetches
	headLimit      = 64 << 10
	headWait       = 10 * time.Second // a request's head and body arrive within this, as live.py asks
	idleWait       = 75 * time.Second
	streamType     = "application/x-frostline-live"
	maxPassBody    = 1 << 40
	// sent and not acknowledged for this long: the browser is gone. On a 270 ms link losing 20 % each way, a connection that is
	// alive goes 45 s with data unacknowledged often enough (MEASURED 12-18: 2 to 4 times in a 200 s visit) that the kernel ended
	// the page's stream, the edge then every lane of the page, and the browser saw ERR_CONNECTION_RESET and started over. At
	// 180 s: none in the same visits. A browser that is gone holds its connections this long, within maxConns and their eviction;
	// its page's stream ends sooner when a newer page of its token asks for one (endSilent), so a share link is not locked out
	goneAfter = 180 * time.Second
)

type server struct {
	upstream func(context.Context) (net.Conn, error)
	viewers  sync.Map // a page's id -> *tileLink
	conns    map[net.Conn]*held
	hosts    map[string]bool // the Host headers answered (allowedHosts); none answers nothing
	// the Host the canvas server answers, given it in place of the browser's: live.py checks Host against its own address
	upstreamHost string
	frontKey     []byte // the account's host token, to vouch for a proof request's Host (front.go); nil: no vouching
	mu           sync.Mutex
	joining      sync.Mutex // held while a page's connection is counted and let in (tileLink.join)
	lanes        int
	origin       string // the review page's, whose pages may open connections too
	verbose      bool
	squeeze      squeezer      // the static files' gzip (squeeze.go)
	ping         time.Duration // how often a page's connections are pinged; 0: pingEvery (tests make it short)
}

func main() {
	listen := flag.String("listen", "127.0.0.1:8487", "the address browsers open")
	upstream := flag.String("upstream", "127.0.0.1:7447", "the canvas server: an address, IP:PORT (never a name), or unix:PATH in a folder only this account can open")
	verbose := flag.Bool("v", false, "say what each viewer's link carries, every 5 s (no tokens, no content)")
	origin := flag.String("origin", "", "the review page's origin, whose take-over opens this canvas (as live.py's --origin)")
	lanes := flag.Int("lanes", 8, "how many connections a page opens for pictures")
	onTailnet := flag.Bool("listen-tailnet", false, "let -listen be a tailnet address (100.64.0.0/10); without it, loopback only")
	upstreamHost := flag.String("upstream-host", "", "the canvas server's own address, IP:PORT (its --listen), given to it as Host and proven by; default: -upstream's, "+
		"needed with unix:PATH. The -upstream it is reached at (a unix:PATH or a forward) must be one only this account can open or bind")
	tokenFile := flag.String("token-file", "", "the account's host token, the file the canvas server reads (its --token-file, by default "+
		"~/.config/frostline-canvas/token): with it the edge vouches for the Host a page's proof request named, and proves each "+
		"connection to the canvas server before it sends anything on it. A link, a file of another account or one its group or "+
		"others may open is refused. Without it a page's proof fails through the edge, and the page sends its token nowhere. "+
		"Read once, at start: restart the edge after a new token (until then pages through it fail closed)")
	var allow []string
	flag.Func("allow-host", "a Host header to answer besides the -listen address (and localhost:PORT on loopback): NAME:PORT, repeatable",
		func(v string) error { allow = append(allow, v); return nil })
	flag.Parse()
	if *lanes < 0 || *lanes > maxSockets-1 {
		log.Fatalf("-lanes is 0 to %d", maxSockets-1)
	}
	if err := checkListen(*listen, *onTailnet); err != nil {
		log.Fatal(err)
	}
	if err := checkUpstream(*upstream); err != nil {
		log.Fatal(err)
	}
	if *upstreamHost == "" && !strings.HasPrefix(*upstream, "unix:") {
		*upstreamHost = *upstream
	}
	if *upstreamHost == "" {
		log.Fatal("-upstream unix:PATH needs -upstream-host: the HOST:PORT the canvas server listens on")
	}
	if err := checkAddress("-upstream-host", *upstreamHost); err != nil {
		log.Fatal(err)
	}
	var front []byte
	if *tokenFile != "" {
		got, err := readToken(*tokenFile)
		if err != nil {
			log.Fatalf("-token-file refused: %v", err)
		}
		front = []byte(got)
	}
	if err := run(*listen, *upstream, *upstreamHost, *origin, allow, front, *lanes, *verbose); err != nil {
		log.Fatal(err)
	}
}

func run(listen, upstream, upstreamHost, origin string, allow []string, front []byte, lanes int, verbose bool) error {
	ctx, stop := signal.NotifyContext(context.Background(), os.Interrupt, syscall.SIGTERM)
	defer stop()
	var lc net.ListenConfig
	l, err := lc.Listen(ctx, "tcp", listen)
	if err != nil {
		return err
	}
	network, address := "tcp", upstream
	if path, ok := strings.CutPrefix(address, "unix:"); ok {
		network, address = "unix", path
	}
	s := &server{verbose: verbose, lanes: lanes, origin: origin, conns: map[net.Conn]*held{}, hosts: allowedHosts(l.Addr().String(), allow),
		upstreamHost: upstreamHost, frontKey: front, upstream: func(ctx context.Context) (net.Conn, error) {
			var d net.Dialer
			return d.DialContext(ctx, network, address)
		}}
	go func() { <-ctx.Done(); _ = l.Close() }()
	fmt.Printf("edge: %s -> %s\n", l.Addr(), upstream)
	s.serve(ctx, l)
	return nil
}

func (s *server) serve(ctx context.Context, l net.Listener) {
	for {
		c, err := l.Accept()
		if err != nil {
			if ctx.Err() != nil || errors.Is(err, net.ErrClosed) {
				return
			}
			time.Sleep(50 * time.Millisecond)
			continue
		}
		if !s.admit(c) {
			_ = c.Close()
			continue
		}
		go func() {
			defer s.forget(c)
			if err := s.conn(ctx, c); err != nil && s.verbose && !errors.Is(err, io.EOF) && !errors.Is(err, net.ErrClosed) {
				log.Printf("edge: %v", err)
			}
		}()
	}
}

// held is one browser connection. A trusted one had a request whose token the canvas server checked and found good (the reply
// said so, in authedField), or is a connection of such a page's: a flood of others never ends it.
type held struct {
	since   time.Time
	last    time.Time // when it last carried a request or a message of the page's
	key     string    // a trusted one's token, as its Authorization
	trusted bool
}

// admit takes a new connection. When full, the oldest that is not trusted ends for it, unless that one is younger than a second.
func (s *server) admit(c net.Conn) bool {
	s.mu.Lock()
	defer s.mu.Unlock()
	now := time.Now()
	if len(s.conns) >= maxConns {
		var victim net.Conn
		oldest := now.Add(-time.Second)
		for k, h := range s.conns {
			if !h.trusted && h.since.Before(oldest) {
				victim, oldest = k, h.since
			}
		}
		if victim == nil {
			return false
		}
		delete(s.conns, victim)
		_ = victim.Close()
	}
	s.conns[c] = &held{since: now, last: now}
	// a browser that went without a word is gone after goneAfter, not after a quarter of an hour; and one whose packets are lost
	// in a row is tried again within a second each time, not after waits that double
	if t, ok := c.(*net.TCPConn); ok {
		if raw, err := t.SyscallConn(); err == nil {
			_ = raw.Control(tuneBrowserConn) // Linux only (sockopt_linux.go): elsewhere these numbers are other options
		}
	}
	return true
}

// trust marks a connection as one of a token the canvas server found good (key: that Authorization). Trusted connections are
// bounded, trustedOfToken of one token and trustedMost in all, so that one link's holder cannot take every place and a new page
// always finds room. Past a bound the longest idle one ends: of the same token, or else of the token that holds the most.
func (s *server) trust(c net.Conn, key string) {
	s.mu.Lock()
	defer s.mu.Unlock()
	h := s.conns[c]
	if h == nil {
		return
	}
	h.last = time.Now()
	if h.trusted && h.key == key {
		return
	}
	h.trusted = false // it is counted again, under the token it has now
	all, of := 0, map[string]int{}
	for _, o := range s.conns {
		if o.trusted {
			all++
			of[o.key]++
		}
	}
	switch {
	case of[key] >= trustedOfToken:
		s.evict(key)
	case all >= trustedMost:
		most := ""
		for k, n := range of {
			if n > of[most] || n == of[most] && k < most {
				most = k
			}
		}
		s.evict(most)
	}
	h.trusted, h.key = true, key
}

// evict ends the trusted connection of key that has been idle the longest. The caller holds s.mu.
func (s *server) evict(key string) {
	var victim net.Conn
	var since time.Time
	for k, o := range s.conns {
		if o.trusted && o.key == key && (victim == nil || o.last.Before(since)) {
			victim, since = k, o.last
		}
	}
	if victim != nil {
		delete(s.conns, victim)
		_ = victim.Close()
	}
}

// touch notes that a connection carried something: of trusted ones, the longest idle ends first.
func (s *server) touch(conns ...net.Conn) {
	now := time.Now()
	s.mu.Lock()
	defer s.mu.Unlock()
	for _, c := range conns {
		if h := s.conns[c]; h != nil {
			h.last = now
		}
	}
}

func (s *server) forget(c net.Conn) {
	s.mu.Lock()
	delete(s.conns, c)
	s.mu.Unlock()
	_ = c.Close()
}

// drop ends a browser connection with what it still holds unsent: a page whose token was taken back gets no picture more.
func drop(c net.Conn) {
	if t, ok := c.(*net.TCPConn); ok {
		_ = t.SetLinger(0)
	}
	_ = c.Close()
}

// gone says whether the canvas server has closed this idle connection.
func gone(up net.Conn, back *bufio.Reader) bool {
	_ = up.SetReadDeadline(time.Now().Add(time.Millisecond))
	_, err := back.Peek(1)
	_ = up.SetReadDeadline(time.Time{})
	return !errors.Is(err, os.ErrDeadlineExceeded) // an answer nobody asked for is no better than an end
}

// head is one message's head as it came, and the two facts that say where it ends.
type head struct {
	raw    []byte
	first  string // the request or status line
	fields textproto.MIMEHeader
}

func readHead(r *bufio.Reader) (*head, error) {
	var raw bytes.Buffer
	for {
		line, err := r.ReadSlice('\n')
		raw.Write(line)
		if err != nil {
			return nil, err
		}
		if raw.Len() > headLimit {
			return nil, errors.New("a head past the limit")
		}
		if len(bytes.TrimRight(line, "\r\n")) == 0 && raw.Len() > len(line) {
			break
		}
	}
	first, rest, _ := bytes.Cut(raw.Bytes(), []byte("\n"))
	fields, err := textproto.NewReader(bufio.NewReader(bytes.NewReader(rest))).ReadMIMEHeader()
	if err != nil {
		return nil, err
	}
	for name := range fields { // Go reads on after such a line; for the canvas server's parser the head ends there, and the rest is a body
		if strings.ContainsAny(name, " \t") {
			return nil, errors.New("a field name with a blank")
		}
	}
	return &head{raw: raw.Bytes(), first: strings.TrimSpace(string(first)), fields: fields}, nil
}

// length is the body's length; -1 when the head gives none.
func (h *head) length() (int64, error) {
	if h.fields.Get("Transfer-Encoding") != "" {
		return -1, nil
	}
	v := h.fields.Get("Content-Length")
	if v == "" {
		return -1, nil
	}
	n, err := strconv.ParseInt(v, 10, 64)
	if err != nil || n < 0 || len(h.fields.Values("Content-Length")) > 1 {
		return 0, errors.New("a content length that is none")
	}
	return n, nil
}

// conn serves one browser connection: a request in, its reply out, until either side ends or a stream takes it over.
func (s *server) conn(ctx context.Context, c net.Conn) error {
	from := bufio.NewReaderSize(c, 32<<10)
	var up net.Conn
	var back *bufio.Reader
	defer func() {
		if up != nil {
			_ = up.Close()
		}
	}()
	for {
		_ = c.SetReadDeadline(time.Now().Add(idleWait))
		if _, err := from.Peek(1); err != nil {
			return err
		}
		_ = c.SetReadDeadline(time.Now().Add(headWait))
		request, err := readHead(from)
		if err != nil {
			return err
		}
		n, err := request.length()
		if err != nil || request.fields.Get("Transfer-Encoding") != "" { // the canvas's page sends a length or no body
			_, _ = io.WriteString(c, "HTTP/1.1 400 Bad Request\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")
			return err
		}
		if !s.hostOK(request) { // every kind of connection: a fetch, the stream, a WebSocket
			refuseHost(c)
			return errors.New("a request for another host")
		}
		if misspelled(request) { // of every kind too, before anything is counted by its token
			refuseSpelling(c)
			return errors.New("a request that is not spelled as the canvas server reads it")
		}
		s.touch(c)
		if strings.HasPrefix(request.first, "GET /v1/pictures ") {
			return s.pictures(c, from, request)
		}
		tiles, known := takesTiles(request.first)
		if !known { // it would stand in front of every device's pictures
			_, _ = io.WriteString(c, "HTTP/1.1 400 Bad Request\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")
			return errors.New("a page asked for records the edge does not carry")
		}
		if tiles && strings.HasPrefix(request.first, "GET /v1/stream?") { // a page that went without a word gives its stream up
			s.endSilent(request.fields.Get("Authorization"), time.Now())
		}
		if up != nil && gone(up, back) { // it idled past the server's patience: this request gets a new one
			_ = up.Close()
			up = nil
		}
		if up == nil {
			if up, err = s.dial(ctx); err != nil { // proven to reach the token's holder before anything goes on it
				_, _ = io.WriteString(c, "HTTP/1.1 502 Bad Gateway\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")
				return fmt.Errorf("the canvas server: %w", err)
			}
			back = bufio.NewReaderSize(up, 256<<10)
		}
		// the canvas server's own name; only it says authedField, and only the edge says the front and check fields
		raw, err := rewrite(request, s.upstreamHost, authedField, frontField, frontProofField, edgeCheckField)
		if err != nil {
			_, _ = io.WriteString(c, "HTTP/1.1 400 Bad Request\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")
			return err
		}
		raw = s.vouch(raw, request)
		if _, err := up.Write(raw); err != nil {
			return err
		}
		if n > 0 {
			_ = c.SetReadDeadline(time.Now().Add(headWait + time.Duration(n/(64<<10))*time.Second))
			if _, err := io.CopyN(up, from, n); err != nil {
				return err
			}
		}
		_ = c.SetReadDeadline(time.Time{})
		reply, err := readHead(back)
		if err != nil {
			return err
		}
		authed := reply.fields.Get(authedField) == "1"
		if reply.raw, err = rewrite(reply, "", authedField); err != nil { // no page sees it
			return err
		}
		reply.fields.Del(authedField)
		if authed && request.fields.Get("Authorization") != "" {
			s.trust(c, request.fields.Get("Authorization"))
		}
		if whole, lerr := reply.length(); lerr == nil && squeezable(request, reply, whole) { // squeeze.go
			body := make([]byte, whole)
			if _, err := io.ReadFull(back, body); err != nil {
				return err
			}
			gz, err := s.squeeze.squeeze(body)
			if err != nil {
				return err
			}
			if _, err := c.Write(append(squeezedHead(reply, len(gz)), gz...)); err != nil {
				return err
			}
			if strings.EqualFold(reply.fields.Get("Connection"), "close") || strings.HasPrefix(reply.first, "HTTP/1.0") {
				return nil
			}
			continue
		}
		if _, err := c.Write(reply.raw); err != nil {
			return err
		}
		if reply.fields.Get("Content-Type") == streamType && tiles && authed { // its token is the one its connections must bring
			return s.stream(ctx, c, from, up, back, request)
		}
		size, err := reply.length()
		if err != nil {
			return err
		}
		bodyless := strings.HasPrefix(request.first, "HEAD ") || strings.Contains(reply.first, " 204 ") || strings.Contains(reply.first, " 304 ")
		switch {
		case bodyless:
		case size >= 0:
			if _, err := io.CopyN(c, back, size); err != nil {
				return err
			}
		default: // it ends with its connection
			_, err := io.Copy(c, io.LimitReader(back, maxPassBody))
			return err
		}
		if strings.EqualFold(reply.fields.Get("Connection"), "close") || strings.HasPrefix(reply.first, "HTTP/1.0") {
			return nil
		}
	}
}
