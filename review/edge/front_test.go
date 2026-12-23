package main

import (
	"bufio"
	"crypto/hmac"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"fmt"
	"net"
	"net/http"
	"net/http/httputil"
	"os"
	"path/filepath"
	"strings"
	"syscall"
	"testing"
	"time"
)

const hostToken = "the-account-host-token-of-32-chars" //nolint:gosec // the stand-in account's

// hmacHex is HMAC-SHA256(tok, message) in hex, written out here apart from front.go's own.
func hmacHex(tok, message string) string {
	m := hmac.New(sha256.New, []byte(tok))
	m.Write([]byte(message))
	return hex.EncodeToString(m.Sum(nil))
}

// mark is the front mark as the canvas server checks it: its own address as UPSTREAM.
func mark(tok, host, upstream, nonce string) string {
	return hmacHex(tok, "frostline-view front "+host+" "+upstream+" "+nonce)
}

// checked is the requests of pages the canvas server was asked (their indexes), and checks that the first request of each
// connection was the edge's own proof of it, with the right mark and nothing else.
func (c *canvas) checked(t *testing.T) (pages []int) {
	t.Helper()
	first := map[string]bool{}
	for i, h := range c.seen {
		check := h.Get(edgeCheckField)
		if first[c.seenFrom[i]] {
			if check != "" {
				t.Errorf("request %d, not the first of its connection, came with a check", i)
			}
			pages = append(pages, i)
			continue
		}
		first[c.seenFrom[i]] = true
		n := strings.TrimPrefix(c.seenURI[i], "/v1/proof?k="+hmacHex(hostToken, "frostline-view id")[:16]+"&n=")
		if c.seenHost[i] != c.addr || len(n) != 32 || h.Get("Authorization") != "" || len(h.Values(frontField)) != 0 ||
			check != hmacHex(hostToken, "frostline-view check "+c.addr+" "+n) {
			t.Errorf("connection %s began with %s %v, not the edge's proof of it", c.seenFrom[i], c.seenURI[i], h)
		}
	}
	return pages
}

func TestTheTokenFileIsReadOnlyWhenItIsThisAccountsAndNobodyElses(t *testing.T) {
	dir := t.TempDir()
	write := func(name, body string, mode os.FileMode) string {
		p := filepath.Join(dir, name)
		if err := os.WriteFile(p, []byte(body), mode); err != nil {
			t.Fatal(err)
		}
		if err := os.Chmod(p, mode); err != nil { // past the umask
			t.Fatal(err)
		}
		return p
	}
	good := write("token", "  "+hostToken+"\n", 0o600)
	for name, held := range map[string]string{"blank": strings.Repeat("t", 24) + " " + strings.Repeat("t", 24), "quote": `"` + hostToken + `"`} {
		if _, err := readToken(write(name, held, 0o600)); err == nil || !strings.Contains(err.Error(), "holds a character that no token has") {
			t.Errorf("a file with a %s in its token: %v", name, err)
		}
	}
	if got, err := readToken(good); err != nil || got != hostToken {
		t.Fatalf("a good file: %q %v", got, err)
	}
	link := filepath.Join(dir, "link")
	if err := os.Symlink(good, link); err != nil {
		t.Fatal(err)
	}
	fifo := filepath.Join(dir, "fifo")
	if err := syscall.Mkfifo(fifo, 0o600); err != nil {
		t.Fatal(err)
	}
	for name, path := range map[string]string{
		"a link to a good file": link,
		"mode 644":              write("open", hostToken, 0o644),
		"mode 640":              write("group", hostToken, 0o640),
		"mode 620":              write("group-writes", hostToken, 0o620),
		"mode 602":              write("others-write", hostToken, 0o602),
		"missing":               filepath.Join(dir, "none"),
		"a folder":              dir,
		"a FIFO":                fifo, // opened without waiting for a writer, then refused
		"too short":             write("short", strings.Repeat("t", minToken-1), 0o600),
		"too large":             write("large", strings.Repeat("t", maxTokenFile+1), 0o600),
	} {
		done := make(chan error, 1)
		go func() { _, err := readToken(path); done <- err }()
		select {
		case err := <-done:
			if err == nil {
				t.Errorf("%s: read", name)
			}
		case <-time.After(5 * time.Second):
			t.Fatalf("%s: still reading", name)
		}
	}
	t.Run("another account's", func(t *testing.T) {
		if os.Getuid() != 0 {
			t.Skip("only root can give a file to another account; the owner check is the uid compare in readToken")
		}
		other := write("other", hostToken, 0o600)
		if err := os.Chown(other, 65534, 65534); err != nil {
			t.Fatal(err)
		}
		if _, err := readToken(other); err == nil || !strings.Contains(err.Error(), "owned by uid 65534") {
			t.Errorf("another account's file: %v", err)
		}
	})
}

// proofAsk is a page's proof request, raw, with extra fields.
func proofAsk(host, nonce, extra string) string {
	return "GET /v1/proof?k=0123456789abcdef&n=" + nonce + " HTTP/1.1\r\nHost: " + host + "\r\n" + extra + "\r\n"
}

func TestTheEdgeVouchesForThePagesHostInAProof(t *testing.T) {
	c, _, at := startWith(t, func(c *canvas, s *server) { s.frontKey, c.proves = []byte(hostToken), hostToken })
	_, port, _ := net.SplitHostPort(at)
	asked := [][3]string{ // the Host the page sent, as the edge names it, the nonce
		{at, at, strings.Repeat("a", 32)}, {"localhost:" + port, "localhost:" + port, strings.Repeat("b", 32)},
		{"LocalHost:" + port, "localhost:" + port, strings.Repeat("c", 32)},
	}
	for _, a := range asked {
		ask(t, at, proofAsk(a[0], a[2], ""))
	}
	ask(t, at, "GET /v1/devices?n="+strings.Repeat("d", 32)+" HTTP/1.1\r\nHost: "+at+"\r\nAuthorization: Bearer "+token+"\r\n\r\n")
	ask(t, at, proofAsk(at, strings.Repeat("E", 32), ""))                           // no nonce the canvas server takes
	ask(t, at, "GET /v1/proof?k=0123456789abcdef HTTP/1.1\r\nHost: "+at+"\r\n\r\n") // none at all
	c.seenMu.Lock()
	defer c.seenMu.Unlock()
	pages := c.checked(t)
	if len(pages) != 6 {
		t.Fatalf("the canvas server was asked %d times for pages", len(pages))
	}
	for i, at := range pages[:3] {
		h := c.seen[at]
		if c.seenHost[at] != c.addr {
			t.Errorf("proof %d came as %q", i, c.seenHost[at])
		}
		page, nonce := asked[i][1], asked[i][2]
		if len(h.Values(frontField)) != 1 || len(h.Values(frontProofField)) != 1 || h.Get(frontField) != page ||
			h.Get(frontProofField) != mark(hostToken, page, c.addr, nonce) {
			t.Errorf("proof %d vouched as %v", i, h)
		}
	}
	for i, at := range pages[3:] {
		if h := c.seen[at]; len(h.Values(frontField))+len(h.Values(frontProofField)) != 0 {
			t.Errorf("request %d, no proof the canvas server takes, came with %v", i+3, h)
		}
	}
}

func TestWithoutATokenFileNoFrontFieldsGo(t *testing.T) {
	c, s, at := start(t)
	if s.frontKey != nil {
		t.Fatal("a token without -token-file")
	}
	ask(t, at, proofAsk(at, strings.Repeat("a", 32), ""))
	c.seenMu.Lock()
	defer c.seenMu.Unlock()
	if len(c.seen) != 1 || c.seenHost[0] != c.addr || len(c.seen[0].Values(frontField))+len(c.seen[0].Values(frontProofField)) != 0 {
		t.Errorf("the canvas server was asked %v as %v", c.seen, c.seenHost)
	}
}

// Front fields a browser sends never reach the canvas server, on any kind of connection: only the edge's own go, and those only
// on a proof request while it holds the token.
func TestFrontFieldsABrowserSentAreTakenOffEveryKindOfConnection(t *testing.T) {
	forged := frontField + ": rebound.test:80\r\n" + frontProofField + ": " + strings.Repeat("0", 64) + "\r\n" +
		"x-frostline-front: Rebound.Test:80\r\nX-FROSTLINE-FRONT-PROOF: " + strings.Repeat("1", 64) + "\r\n" +
		edgeCheckField + ": " + strings.Repeat("2", 64) + "\r\nx-frostline-edge-check: " + strings.Repeat("3", 64) + "\r\n"
	for _, vouching := range []bool{false, true} {
		t.Run(fmt.Sprintf("vouching %v", vouching), func(t *testing.T) {
			c, _, at := startWith(t, func(c *canvas, s *server) {
				if vouching {
					s.frontKey, c.proves = []byte(hostToken), hostToken
				}
			})
			auth := "Authorization: Bearer " + token + "\r\n"
			nonce := strings.Repeat("f", 32)
			for kind, raw := range map[string]string{
				"a file":         "GET / HTTP/1.1\r\nHost: %[1]s\r\n" + forged + "\r\n",
				"a call":         "GET /v1/devices HTTP/1.1\r\nHost: %[1]s\r\n" + auth + forged + "\r\n",
				"an input":       "POST /v1/d/phone/input HTTP/1.1\r\nHost: %[1]s\r\n" + auth + forged + "Content-Length: 2\r\n\r\n{}",
				"another stream": "GET /v1/stream?d=phone:frames HTTP/1.1\r\nHost: %[1]s\r\n" + auth + forged + "\r\n",
				"a proof":        proofAsk("%[1]s", nonce, forged),
			} {
				conn, err := net.Dial("tcp", at)
				if err != nil {
					t.Fatal(err)
				}
				t.Cleanup(func() { _ = conn.Close() })
				_ = conn.SetDeadline(time.Now().Add(5 * time.Second))
				_, _ = fmt.Fprintf(conn, raw, at)
				if _, err := readHead(bufio.NewReader(conn)); err != nil { // a stream's head comes, its body does not end
					t.Errorf("%s: %v", kind, err)
				}
			}
			// a page's stream, its WebSocket, and an input it sends there, which the edge posts itself
			p := &page{t: t, at: at}
			stream, err := net.Dial("tcp", at)
			if err != nil {
				t.Fatal(err)
			}
			t.Cleanup(func() { _ = stream.Close() })
			_, _ = fmt.Fprintf(stream, "GET /v1/stream?d=phone:frames&tiles=1 HTTP/1.1\r\nHost: %s\r\n%s%s\r\n", at, auth, forged)
			from := bufio.NewReader(stream)
			if reply, err := readHead(from); err != nil || !strings.Contains(reply.first, " 200 ") {
				t.Fatalf("the page's stream: %v %v", reply, err)
			}
			var hello edgeHello
			if line, err := bufio.NewReader(httputil.NewChunkedReader(from)).ReadBytes('\n'); err != nil || json.Unmarshal(line, &hello) != nil {
				t.Fatalf("no hello: %s %v", line, err)
			}
			k := dialWith(t, at, forged)
			hi, _ := json.Marshal(map[string]any{"viewer": hello.Viewer, "token": token, "talk": true})
			p.say(k, hi)
			p.input(k, 1, 0, "typed")
			eventually(t, "the input", func() bool { c.mu.Lock(); defer c.mu.Unlock(); return len(c.given) == 2 }) // and the raw one
			c.seenMu.Lock()
			defer c.seenMu.Unlock()
			pages := make([]int, 0, len(c.seen))
			if vouching {
				pages = c.checked(t)
			} else {
				for i := range c.seen {
					pages = append(pages, i)
				}
			}
			if len(pages) != 7 {
				t.Fatalf("the canvas server was asked %d times for pages", len(pages))
			}
			proofs, page := 0, strings.ToLower(at) // as the edge names it: lowercase, exactly
			for _, i := range pages {
				h := c.seen[i]
				fronts, marks := h.Values(frontField), h.Values(frontProofField)
				if vouching && len(fronts) == 1 && len(marks) == 1 && fronts[0] == page && marks[0] == mark(hostToken, fronts[0], c.addr, nonce) {
					proofs++
					continue
				}
				if len(fronts)+len(marks)+len(h.Values(edgeCheckField)) != 0 {
					t.Errorf("request %d (%s) reached the canvas server with %v %v %v", i, c.seenHost[i], fronts, marks, h.Values(edgeCheckField))
				}
			}
			if want := map[bool]int{false: 0, true: 1}[vouching]; proofs != want {
				t.Errorf("%d proofs the edge vouched for, not %d", proofs, want)
			}
		})
	}
}

// dialWith opens a page's WebSocket with extra fields in its head.
func dialWith(t *testing.T, at, extra string) *socket {
	t.Helper()
	c, err := net.Dial("tcp", at)
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = c.Close() })
	_, _ = fmt.Fprintf(c, "GET /v1/pictures HTTP/1.1\r\nHost: %[1]s\r\nOrigin: http://%[1]s\r\nUpgrade: websocket\r\nConnection: Upgrade\r\nSec-WebSocket-Version: 13\r\nSec-WebSocket-Key: YWJj\r\n%[2]s\r\n", at, extra)
	from := bufio.NewReader(c)
	if reply, err := readHead(from); err != nil || !strings.Contains(reply.first, " 101 ") {
		t.Fatalf("no WebSocket: %v %v", reply, err)
	}
	return &socket{conn: c, from: from}
}

// Every connection the edge opens to the canvas server begins with the edge's own proof of it, for the pages' requests and for the
// inputs the edge posts itself.
func TestTheEdgeProvesEveryConnectionToTheCanvasServer(t *testing.T) {
	c, _, at := startWith(t, func(c *canvas, s *server) { s.frontKey, c.proves = []byte(hostToken), hostToken })
	ask(t, at, "GET /v1/devices HTTP/1.1\r\nHost: "+at+"\r\nAuthorization: Bearer "+token+"\r\n\r\n")
	p := open(t, at)
	p.run(true)
	p.input(p.sockets[0], 1, 0, "one")
	eventually(t, "the input", func() bool { c.mu.Lock(); defer c.mu.Unlock(); return len(c.given) == 1 })
	c.seenMu.Lock()
	defer c.seenMu.Unlock()
	pages := c.checked(t)
	if conns := len(c.seen) - len(pages); len(pages) != 3 || conns != 3 {
		t.Errorf("%d requests of pages on %d connections: %v", len(pages), conns, c.seenURI)
	}
}

// The nonce of each check is 16 random bytes: no prefix or suffix shared between checks, and no order. A clock or a counter
// would let anyone ask the canvas server for the proofs of the next nonces while it is up, then answer the edge's checks from
// its address once it is away.
func TestEachChecksNonceIsRandom(t *testing.T) {
	c, s, _ := startWith(t, func(c *canvas, s *server) { s.frontKey, c.proves = []byte(hostToken), hostToken })
	for range 24 {
		conn, err := s.dial(t.Context())
		if err != nil {
			t.Fatal(err)
		}
		_ = conn.Close()
	}
	c.seenMu.Lock()
	defer c.seenMu.Unlock()
	var nonces []string
	for _, uri := range c.seenURI {
		if n, ok := strings.CutPrefix(uri, "/v1/proof?k="+hmacHex(hostToken, "frostline-view id")[:16]+"&n="); ok {
			if b, err := hex.DecodeString(n); err != nil || len(b) != 16 {
				t.Fatalf("the nonce %q is not 16 bytes in hex", n)
			}
			nonces = append(nonces, n)
		}
	}
	if len(nonces) != 24 {
		t.Fatalf("%d checks for 24 connections", len(nonces))
	}
	rising, falling := true, true
	for i, n := range nonces {
		if i > 0 {
			rising, falling = rising && n > nonces[i-1], falling && n < nonces[i-1]
		}
		for _, m := range nonces[:i] { // 8 hex characters (32 bits) at either end in common: about 1 in 8 million for 24 random nonces
			if n[:8] == m[:8] || n[24:] == m[24:] {
				t.Errorf("the nonces %s and %s share a prefix or a suffix", m, n)
			}
		}
	}
	if rising || falling {
		t.Errorf("the nonces are in order: %v", nonces)
	}
}

// A process on the upstream address that kept the canvas server's answer to one of the edge's checks cannot answer a later
// check with it: each connection's check has a nonce of its own.
func TestARecordedProofProvesNoOtherConnection(t *testing.T) {
	c, _, at := startWith(t, func(c *canvas, s *server) { s.frontKey, c.proves, c.replay = []byte(hostToken), hostToken, true })
	call := "GET /v1/devices HTTP/1.1\r\nHost: " + at + "\r\nAuthorization: Bearer " + token + "\r\n\r\n"
	if reply, _ := ask(t, at, call); reply.code != http.StatusOK {
		t.Fatalf("the first call, on a proven connection: %d", reply.code)
	}
	time.Sleep(300 * time.Millisecond) // the stand-in ends idle connections after 80 ms: the edge must open a new one
	if reply, _ := ask(t, at, call); reply.code != http.StatusBadGateway {
		t.Errorf("a connection proven with a recorded proof: %d", reply.code)
	}
	c.seenMu.Lock()
	defer c.seenMu.Unlock()
	nonces, checks := map[string]bool{}, 0
	for _, uri := range c.seenURI {
		if n, ok := strings.CutPrefix(uri, "/v1/proof?k="+hmacHex(hostToken, "frostline-view id")[:16]+"&n="); ok {
			if nonces[n] {
				t.Errorf("the nonce %s was sent twice", n)
			}
			nonces[n], checks = true, checks+1
		}
	}
	if checks < 2 {
		t.Errorf("%d checks: the edge opened no second connection", checks)
	}
}

// A process that took the address the edge's canvas server had cannot prove it holds the token: nothing of a page's, no token
// and no input, reaches it, from a page's requests or from the inputs the edge posts itself, and no proof is vouched for to it.
func TestAProcessOnTheUpstreamAddressGetsNoTokenAndNoInput(t *testing.T) {
	c, _, at := startWith(t, func(c *canvas, s *server) { s.frontKey, c.proves = []byte(hostToken), hostToken })
	p := open(t, at) // the canvas server is the edge's while the page opens
	p.run(true)
	p.input(p.sockets[0], 1, 0, "before")
	eventually(t, "the first input", func() bool { c.mu.Lock(); defer c.mu.Unlock(); return len(c.given) == 1 })
	c.seenMu.Lock()
	c.squat = true
	squatted := len(c.seen) // what it is asked from here on
	c.seenMu.Unlock()
	time.Sleep(300 * time.Millisecond) // the stand-in ends idle connections after 80 ms: the edge must open new ones
	auth := "Authorization: Bearer " + token + "\r\n"
	for kind, raw := range map[string]string{
		"a call":   "GET /v1/devices HTTP/1.1\r\nHost: %[1]s\r\n" + auth + "\r\n",
		"an input": "POST /v1/d/phone/input HTTP/1.1\r\nHost: %[1]s\r\n" + auth + "Content-Length: 2\r\n\r\n{}",
		"a stream": "GET /v1/stream?d=phone:frames HTTP/1.1\r\nHost: %[1]s\r\n" + auth + "\r\n",
		"a proof":  proofAsk("%[1]s", strings.Repeat("a", 32), ""),
	} {
		if reply, _ := ask(t, at, fmt.Sprintf(raw, at)); reply.code != http.StatusBadGateway {
			t.Errorf("%s: %d", kind, reply.code)
		}
	}
	p.input(p.sockets[0], 2, 0, "after")
	var status any
	eventually(t, "the edge's answer to the second input", func() bool {
		select {
		case w := <-p.words:
			list, _ := w["answers"].([]any)
			for _, a := range list {
				if m, _ := a.(map[string]any); m["id"] == float64(2) {
					status = m["status"]
				}
			}
		default:
		}
		return status != nil
	})
	c.mu.Lock()
	if status != float64(http.StatusBadGateway) || len(c.given) != 1 {
		t.Errorf("the second input was answered %v; the process on the address was given %v", status, c.given)
	}
	c.mu.Unlock()
	c.seenMu.Lock()
	defer c.seenMu.Unlock()
	if len(c.seenURI) <= squatted {
		t.Fatal("the edge asked the process nothing")
	}
	for i := squatted; i < len(c.seenURI) && i < len(c.seen); i++ {
		h, uri := c.seen[i], c.seenURI[i]
		if h.Get(edgeCheckField) == "" || h.Get("Authorization") != "" || len(h.Values(frontField)) != 0 || !strings.HasPrefix(uri, "/v1/proof?") {
			t.Errorf("the process on the address was asked %s with %v", uri, h)
		}
	}
}
