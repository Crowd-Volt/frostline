package main

import (
	"bufio"
	"errors"
	"fmt"
	"io"
	"net"
	"net/http"
	"net/http/httputil"
	"os"
	"strings"
	"testing"
	"time"
)

func TestTheEdgeListensOnLoopbackOrATailnetWhenAsked(t *testing.T) {
	for addr, want := range map[string][2]bool{ // [without -listen-tailnet, with it]
		"127.0.0.1:8487": {true, true}, "127.0.0.2:8487": {true, true}, "[::1]:8487": {true, true}, "127.0.0.1:0": {true, true},
		"100.64.0.1:8487": {false, true}, "100.64.0.9:8487": {false, true},
		"100.128.0.1:8487": {false, false}, "100.63.255.255:8487": {false, false}, "10.0.0.1:8487": {false, false},
		"8.8.8.8:8487": {false, false},
		"0.0.0.0:8487": {false, false}, "[::]:8487": {false, false}, ":8487": {false, false}, "localhost:8487": {false, false},
		"view.test:8487": {false, false}, "[fe80::1%lo]:8487": {false, false}, "192.0.2.1:8482": {false, false}, "127.0.0.1": {false, false},
	} {
		for i, tailnet := range []bool{false, true} {
			if got := checkListen(addr, tailnet) == nil; got != want[i] {
				t.Errorf("%s (tailnet %v): allowed %v", addr, tailnet, got)
			}
		}
	}
}

// replied is a reply's status and fields; its body was read and closed.
type replied struct {
	code   int
	header http.Header
}

// ask sends one raw request on a new connection, and reads its reply; the connection stays open.
func ask(t *testing.T, at, raw string) (replied, net.Conn) {
	t.Helper()
	c, err := net.Dial("tcp", at)
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = c.Close() })
	_ = c.SetDeadline(time.Now().Add(5 * time.Second))
	if _, err := io.WriteString(c, raw); err != nil {
		t.Fatal(err)
	}
	reply, err := http.ReadResponse(bufio.NewReader(c), nil)
	if err != nil {
		t.Fatalf("%q: %v", raw, err)
	}
	_, _ = io.Copy(io.Discard, io.LimitReader(reply.Body, 1<<20))
	_ = reply.Body.Close()
	_ = c.SetDeadline(time.Time{})
	return replied{reply.StatusCode, reply.Header}, c
}

// heldOf is what the edge holds of the browser's end c.
func heldOf(s *server, c net.Conn) (held, bool) {
	s.mu.Lock()
	defer s.mu.Unlock()
	for k, h := range s.conns {
		if k.RemoteAddr().String() == c.LocalAddr().String() {
			return *h, true
		}
	}
	return held{}, false
}

func (c *canvas) asked() int {
	c.seenMu.Lock()
	defer c.seenMu.Unlock()
	return len(c.seen)
}

// The edge dials the canvas server at an address, never a name, the unspecified address or an abstract socket: localhost
// would be [::1] first, where live.py does not listen and any account may, [::] is dialed as [::1], and anyone may bind @NAME.
func TestTheEdgeDialsAnAddressNeverAName(t *testing.T) {
	for addr, want := range map[string]bool{
		"127.0.0.1:7447": true, "[::1]:7447": true, "100.64.0.1:7447": true, "unix:/run/user/1000/canvas.sock": true,
		"localhost:7447": false, "LOCALHOST:7447": false, "view.test:7447": false, "localhost.:7447": false, "[fe80::1%lo]:7447": false,
		"127.0.0.1": false, ":7447": false, "": false,
		"[::]:7447": false, "0.0.0.0:7447": false, "[::ffff:0.0.0.0]:7447": false, "unix:@frostline-canvas": false, "unix:": false,
	} {
		if got := checkUpstream(addr) == nil; got != want {
			t.Errorf("%q: allowed %v", addr, got)
		}
	}
	for addr, want := range map[string]bool{ // -upstream-host: the canvas server's own address
		"127.0.0.1:7447": true, "[::1]:7447": true, "100.64.0.1:7447": true,
		"localhost:7447": false, "view.test:7447": false, "[::]:7447": false, "0.0.0.0:7447": false, "unix:/x": false, "": false,
	} {
		if got := checkAddress("-upstream-host", addr) == nil; got != want {
			t.Errorf("-upstream-host %q: allowed %v", addr, got)
		}
	}
}

// A page of another site whose name was made to point here (DNS rebinding) gets nothing through, on any kind of connection.

func TestAnotherHostIsRefusedOnEveryKindOfConnection(t *testing.T) {
	c, _, at := start(t)
	_, port, _ := net.SplitHostPort(at)
	auth := "Authorization: Bearer " + token + "\r\n"
	upgrade := "Upgrade: websocket\r\nConnection: Upgrade\r\nSec-WebSocket-Version: 13\r\nSec-WebSocket-Key: YWJj\r\n"
	for _, host := range []string{"rebound.test:" + port, "127.0.0.1:1", "localhost", "", "127.0.0.1:" + port + ".rebound.test"} {
		for kind, raw := range map[string]string{
			"a file":          "GET / HTTP/1.1\r\nHost: %[1]s\r\n\r\n",
			"a call":          "GET /v1/devices HTTP/1.1\r\nHost: %[1]s\r\n" + auth + "\r\n",
			"an input":        "POST /v1/d/phone/input HTTP/1.1\r\nHost: %[1]s\r\n" + auth + "Content-Length: 2\r\n\r\n{}",
			"a page's stream": "GET /v1/stream?d=phone:frames&tiles=1 HTTP/1.1\r\nHost: %[1]s\r\n" + auth + "\r\n",
			"another stream":  "GET /v1/stream?d=phone:frames HTTP/1.1\r\nHost: %[1]s\r\n" + auth + "\r\n",
			"a WebSocket":     "GET /v1/pictures HTTP/1.1\r\nHost: %[1]s\r\nOrigin: http://%[1]s\r\n" + upgrade + "\r\n",
		} {
			if reply, _ := ask(t, at, fmt.Sprintf(raw, host)); reply.code != http.StatusMisdirectedRequest {
				t.Errorf("%s for %q: %d", kind, host, reply.code)
			}
		}
	}
	for kind, raw := range map[string]string{
		"no Host":  "GET / HTTP/1.1\r\n\r\n",
		"two Host": "GET / HTTP/1.1\r\nHost: " + at + "\r\nHost: rebound.test\r\n\r\n",
		"two Host, the other first": "GET /v1/pictures HTTP/1.1\r\nHost: rebound.test\r\nHost: " + at + "\r\nOrigin: http://rebound.test\r\n" + upgrade +
			"\r\n",
	} {
		if reply, _ := ask(t, at, raw); reply.code != http.StatusMisdirectedRequest {
			t.Errorf("%s: %d", kind, reply.code)
		}
	}
	if n := c.asked(); n != 0 {
		t.Errorf("the canvas server was asked %d times for another host", n)
	}
	for _, host := range []string{at, "localhost:" + port, "LocalHost:" + port} {
		if reply, _ := ask(t, at, "GET / HTTP/1.1\r\nHost: "+host+"\r\n\r\n"); reply.code != http.StatusOK {
			t.Errorf("its own name %q: %d", host, reply.code)
		}
	}
}

func TestAHostAskedForIsAnswered(t *testing.T) {
	_, s, at := start(t)
	s.hosts = allowedHosts(at, []string{"view.box.test:8487"})
	if reply, _ := ask(t, at, "GET / HTTP/1.1\r\nHost: view.box.test:8487\r\n\r\n"); reply.code != http.StatusOK {
		t.Error(reply.code)
	}
	if reply, _ := ask(t, at, "GET / HTTP/1.1\r\nHost: view.box.test:8488\r\n\r\n"); reply.code != http.StatusMisdirectedRequest {
		t.Error(reply.code)
	}
	if hosts := allowedHosts("100.64.0.1:8487", nil); len(hosts) != 1 || !hosts["100.64.0.1:8487"] {
		t.Errorf("a tailnet address answers %v", hosts)
	}
}

// A page's other connections name the host its stream named: a page of another name (both answered here) is another page.
func TestAPagesConnectionNamesItsStreamsHost(t *testing.T) {
	_, s, at := start(t)
	_, port, _ := net.SplitHostPort(at)
	p := open(t, at)
	other := "localhost:" + port
	c, err := net.Dial("tcp", at)
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = c.Close() })
	_, _ = fmt.Fprintf(c, "GET /v1/pictures HTTP/1.1\r\nHost: %[1]s\r\nOrigin: http://%[1]s\r\nUpgrade: websocket\r\nConnection: Upgrade\r\nSec-WebSocket-Version: 13\r\nSec-WebSocket-Key: YWJj\r\n\r\n", other)
	from := bufio.NewReader(c)
	if reply, err := readHead(from); err != nil || !strings.Contains(reply.first, " 101 ") {
		t.Fatalf("no WebSocket for %s: %v %v", other, reply, err)
	}
	k := &socket{conn: c, from: from}
	p.say(k, fmt.Appendf(nil, `{"viewer":%q,"token":%q,"talk":true}`, p.hello.Viewer, token))
	if _, err := hear(k); err == nil {
		t.Error("a connection of another host joined the page")
	}
	found, _ := s.viewers.Load(p.hello.Viewer)
	if link, _ := found.(*tileLink); link.talk != nil || len(link.sockets) != 0 {
		t.Error("a connection of another host is one of the page's")
	}
}

// The canvas server is given its own name as Host, so it needs no other; and never a mark that only it may give.
func TestTheCanvasServerIsGivenItsOwnNameAndNoMark(t *testing.T) {
	c, _, at := start(t)
	ask(t, at, "GET / HTTP/1.1\r\nHost: "+at+"\r\n"+authedField+": 1\r\nx-frostline-authed: 1\r\n\r\n")
	ask(t, at, "GET /v1/devices HTTP/1.1\r\nHost: "+at+"\r\nAuthorization: Bearer "+token+"\r\n"+authedField+": 1\r\n\r\n")
	open(t, at)
	c.seenMu.Lock()
	defer c.seenMu.Unlock()
	if len(c.seen) != 3 {
		t.Fatalf("the canvas server was asked %d times", len(c.seen))
	}
	for i, h := range c.seen {
		if c.seenHost[i] != c.addr || len(h.Values(authedField)) != 0 {
			t.Errorf("request %d came as %q with %v", i, c.seenHost[i], h)
		}
	}
}

// Only a reply that says the token was good trusts a connection: a token of any words, or a mark the browser sent itself,
// do not. And no page sees the mark.
func TestOnlyAGoodTokenTrustsAConnection(t *testing.T) {
	_, s, at := start(t)
	for name, raw := range map[string]string{
		"any token, a file":          "GET / HTTP/1.1\r\nHost: %s\r\nAuthorization: Bearer nonsense\r\n\r\n",
		"the token, a file":          "GET /canvas/app.js HTTP/1.1\r\nHost: %s\r\nAuthorization: Bearer " + token + "\r\n\r\n",
		"any token, a call":          "GET /v1/devices HTTP/1.1\r\nHost: %s\r\nAuthorization: Bearer nonsense\r\n\r\n",
		"a mark of its own":          "GET / HTTP/1.1\r\nHost: %s\r\nAuthorization: Bearer nonsense\r\n" + authedField + ": 1\r\n\r\n",
		"a mark of its own, no auth": "GET /v1/devices HTTP/1.1\r\nHost: %s\r\n" + authedField + ": 1\r\n\r\n",
	} {
		_, c := ask(t, at, fmt.Sprintf(raw, at))
		if h, ok := heldOf(s, c); !ok || h.trusted {
			t.Errorf("%s: held %v, trusted %v", name, ok, h.trusted)
		}
	}
	reply, c := ask(t, at, "GET /v1/devices HTTP/1.1\r\nHost: "+at+"\r\nAuthorization: Bearer "+token+"\r\n\r\n")
	if h, ok := heldOf(s, c); reply.code != http.StatusOK || !ok || !h.trusted || h.key != "Bearer "+token {
		t.Errorf("the token: %d, trusted %v", reply.code, h.trusted)
	}
	if v := reply.header.Values(authedField); len(v) != 0 {
		t.Errorf("the browser saw %s: %v", authedField, v)
	}
}

// A token has one spelling: any other is refused here, on every kind of connection, before the canvas server is asked or a connection is
// counted by it.
func TestATokenHasOneSpelling(t *testing.T) {
	c, s, at := start(t)
	good := "Authorization: Bearer " + token + "\r\n"
	kinds := map[string]string{
		"a file":          "GET / HTTP/1.1\r\nHost: %s\r\n%s\r\n",
		"a call":          "GET /v1/devices HTTP/1.1\r\nHost: %s\r\n%s\r\n",
		"an input":        "POST /v1/d/phone/input HTTP/1.1\r\nHost: %s\r\n%sContent-Length: 2\r\n\r\n{}",
		"a page's stream": "GET /v1/stream?d=phone:frames&tiles=1 HTTP/1.1\r\nHost: %s\r\n%s\r\n",
		"a WebSocket": "GET /v1/pictures HTTP/1.1\r\nHost: %[1]s\r\n%[2]sOrigin: http://%[1]s\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n" +
			"Sec-WebSocket-Version: 13\r\nSec-WebSocket-Key: YWJj\r\n\r\n",
	}
	for name, fields := range map[string]string{
		"a blank more":               "Authorization: Bearer  " + token + "\r\n",
		"a tab":                      "Authorization: Bearer\t" + token + "\r\n",
		"a blank after it":           "Authorization: Bearer " + token + " \r\n",
		"another case":               "Authorization: bearer " + token + "\r\n",
		"in quotes":                  "Authorization: Bearer \"" + token + "\"\r\n",
		"no token":                   "Authorization: Bearer \r\n",
		"only a token":               "Authorization: " + token + "\r\n",
		"on a second line":           "Authorization: Bearer\r\n " + token + "\r\n",
		"twice":                      good + good,
		"twice, the other one first": "Authorization: Bearer other\r\n" + good,
	} {
		for kind, raw := range kinds {
			reply, conn := ask(t, at, fmt.Sprintf(raw, at, fields))
			if h, _ := heldOf(s, conn); reply.code != http.StatusUnauthorized || h.trusted {
				t.Errorf("%s, %s: %d, trusted %v", name, kind, reply.code, h.trusted)
			}
		}
	}
	// the canvas server's parser ends a line at a carriage return, and the head at a field name with a blank: these get no answer at all
	for name, fields := range map[string]string{
		"inside another field":       "X-Other: a\r" + good + "Authorization: Bearer other\r\n",
		"a carriage return after it": "Authorization: Bearer " + token + "\r\r\n",
		"after a name with a blank":  "Bad Name: x\r\n" + good,
		"a blank after its name":     "Authorization : Bearer " + token + "\r\n",
	} {
		for kind, raw := range kinds {
			conn, err := net.Dial("tcp", at)
			if err != nil {
				t.Fatal(err)
			}
			_ = conn.SetDeadline(time.Now().Add(5 * time.Second))
			_, _ = fmt.Fprintf(conn, raw, at, fields)
			said, err := io.ReadAll(conn)
			_ = conn.Close()
			if errors.Is(err, os.ErrDeadlineExceeded) || len(said) != 0 {
				t.Errorf("%s, %s: answered %q, %v", name, kind, said, err)
			}
		}
	}
	if n := c.asked(); n != 0 {
		t.Errorf("the canvas server was asked %d times", n)
	}
	for _, fields := range []string{good, "authorization:Bearer " + token + "\r\n", "Authorization:  \t Bearer " + token + "\r\n"} { // what is no part of a value
		reply, conn := ask(t, at, fmt.Sprintf(kinds["a call"], at, fields))
		if h, _ := heldOf(s, conn); reply.code != http.StatusOK || !h.trusted || h.key != "Bearer "+token {
			t.Errorf("%q: %d, trusted %v as %q", fields, reply.code, h.trusted, h.key)
		}
	}
}

// The first message of a page's other connections names the token too: in the very letters its stream was opened with.
func TestAPagesConnectionSpellsTheTokenAsItsStream(t *testing.T) {
	_, s, at := start(t)
	p := open(t, at)
	for _, spelled := range []string{" " + token, token + " ", "\t" + token, token + "\r", "Bearer " + token, token + "="} {
		if _, err := hear(p.dial(p.hello.Viewer, spelled, false)); err == nil || counted(s) != 0 {
			t.Errorf("%q joined the page", spelled)
		}
	}
	p.dial(p.hello.Viewer, token, false)
	eventually(t, "the page's own connection", func() bool { return counted(s) == 1 })
}

// A stream the canvas server did not say it found the token good for is passed through: it is no page others may join.
func TestAStreamTheCanvasServerDidNotVouchForIsNoPage(t *testing.T) {
	c, s, at := start(t)
	c.unmarked = true
	conn, err := net.Dial("tcp", at)
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = conn.Close() })
	_, _ = fmt.Fprintf(conn, "GET /v1/stream?d=phone:frames&tiles=1 HTTP/1.1\r\nHost: %s\r\nAuthorization: Bearer %s\r\n\r\n", at, token)
	from := bufio.NewReader(conn)
	reply, err := readHead(from)
	if err != nil {
		t.Fatal(err)
	}
	c.lines <- `{"device":"phone","source":"status"}`
	if line, err := bufio.NewReader(httputil.NewChunkedReader(from)).ReadString('\n'); err != nil || !strings.Contains(line, `"status"`) {
		t.Errorf("the stream began %q %v, not as the canvas server sent it", line, err)
	}
	n := 0
	s.viewers.Range(func(any, any) bool { n++; return true })
	if h, _ := heldOf(s, conn); n != 0 || h.trusted || reply.fields.Get("Content-Type") != streamType {
		t.Errorf("%d pages; trusted %v; %s", n, h.trusted, reply.raw)
	}
}

// Connections that carried requests with made-up tokens for the page's files, as many as the edge holds, never keep out a page.
func TestAFloodWithMadeUpTokensLocksOutNoPage(t *testing.T) {
	_, s, at := start(t)
	for range maxConns + 20 {
		c, err := net.Dial("tcp", at)
		if err != nil {
			t.Fatal(err)
		}
		t.Cleanup(func() { _ = c.Close() })
		_, _ = fmt.Fprintf(c, "GET / HTTP/1.1\r\nHost: %s\r\nAuthorization: Bearer x\r\n%s: 1\r\n\r\n", at, authedField)
		_ = c.SetReadDeadline(time.Now().Add(2 * time.Second))
		if reply, err := http.ReadResponse(bufio.NewReader(c), nil); err == nil {
			_ = reply.Body.Close()
		}
	}
	eventually(t, "the flood to fill it", func() bool { s.mu.Lock(); defer s.mu.Unlock(); return len(s.conns) == maxConns })
	s.mu.Lock()
	for _, h := range s.conns {
		if h.trusted {
			t.Error("a connection with a made-up token is trusted")
		}
		h.since = h.since.Add(-2 * time.Second)
	}
	s.mu.Unlock()
	p := open(t, at)
	if k := p.dial(p.hello.Viewer, token, true); k == nil {
		t.Fatal("a page's connection was not let in")
	}
}

// fill admits n connections, each trusted under key; the first is the longest idle.
func fill(t *testing.T, s *server, key string, n int, base time.Time) []net.Conn {
	t.Helper()
	ends := make([]net.Conn, 0, n)
	for i := range n {
		a, b := net.Pipe()
		t.Cleanup(func() { _ = a.Close(); _ = b.Close() })
		if !s.admit(a) {
			t.Fatalf("connection %d of %s was not admitted", i, key)
		}
		s.trust(a, key)
		s.mu.Lock()
		if h := s.conns[a]; h != nil {
			h.last = base.Add(time.Duration(i) * time.Millisecond)
		}
		s.mu.Unlock()
		ends = append(ends, b)
	}
	return ends
}

func closed(c net.Conn) bool {
	_ = c.SetReadDeadline(time.Now().Add(20 * time.Millisecond))
	_, err := c.Read(make([]byte, 1))
	return errors.Is(err, io.EOF) || errors.Is(err, io.ErrClosedPipe)
}

func (s *server) trusted() map[string]int {
	s.mu.Lock()
	defer s.mu.Unlock()
	of := map[string]int{}
	for _, h := range s.conns {
		if h.trusted {
			of[h.key]++
		}
	}
	return of
}

// One token holds trustedOfToken trusted connections at most, and all tokens trustedMost: past either, the longest idle one goes,
// of the same token or of the token that holds the most. A new page always finds room.
func TestTrustedConnectionsAreBoundedAndTheLongestIdleGoes(t *testing.T) {
	s := &server{conns: map[net.Conn]*held{}}
	base := time.Now().Add(-time.Hour)
	a := fill(t, s, "A", trustedOfToken+5, base)
	if got := s.trusted(); got["A"] != trustedOfToken {
		t.Errorf("one token holds %v", got)
	}
	for i, c := range a {
		if want := i < 5; closed(c) != want {
			t.Errorf("connection %d of A: closed %v", i, !want)
		}
	}
	fill(t, s, "B", trustedMost-trustedOfToken-6, base.Add(time.Minute))
	fill(t, s, "C", 9, base.Add(2*time.Minute)) // the last three find all places taken
	if got := s.trusted(); got["A"] != trustedOfToken-3 || got["B"] != trustedMost-trustedOfToken-6 || got["C"] != 9 {
		t.Errorf("all tokens hold %v", got)
	}
	for i, c := range a[5:9] {
		if want := i < 3; closed(c) != want {
			t.Errorf("connection %d of A, the token that holds the most: closed %v", i+5, !want)
		}
	}
	s.mu.Lock()
	for _, h := range s.conns {
		h.since = h.since.Add(-2 * time.Second)
	}
	s.mu.Unlock()
	fill(t, s, "", maxConns-trustedMost, base) // untrusted: a flood of others
	s.mu.Lock()
	for _, h := range s.conns {
		h.since = h.since.Add(-2 * time.Second)
	}
	s.mu.Unlock()
	if p, _ := net.Pipe(); !s.admit(p) {
		t.Error("a full edge let no new page in")
	}
}

// A page at rest says nothing but its answers to pings: its stream is not idle while it does.
func TestAPagesStreamIsAsBusyAsItsConnections(t *testing.T) {
	_, s, at := start(t)
	p := open(t, at)
	k := p.dial(p.hello.Viewer, token, true)
	eventually(t, "the page's connection", func() bool {
		found, _ := s.viewers.Load(p.hello.Viewer)
		link, _ := found.(*tileLink)
		link.mu.Lock()
		defer link.mu.Unlock()
		return len(link.sockets) == 1
	})
	found, _ := s.viewers.Load(p.hello.Viewer)
	link, _ := found.(*tileLink)
	last := func() time.Time { s.mu.Lock(); defer s.mu.Unlock(); return s.conns[link.stream].last }
	before := last()
	time.Sleep(30 * time.Millisecond)
	_, _ = k.conn.Write([]byte{0x80 | opPong, 0x80, 1, 2, 3, 4})
	eventually(t, "the stream to be busy", func() bool { return last().After(before) })
}
