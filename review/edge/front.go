package main

import (
	"bufio"
	"context"
	"crypto/hmac"
	"crypto/rand"
	"crypto/sha256"
	"crypto/subtle"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net"
	"net/http"
	"net/url"
	"os"
	"regexp"
	"strings"
	"syscall"
	"time"
	"unicode"
)

// A page sends its token only to a server that proves it holds it: GET /v1/proof answers HMAC-SHA256(token, "frostline-view
// proof HOST NONCE"), HOST the Host the page asked. Through the edge the canvas server is given its own name as Host, so on its
// own it would sign that name and the page would refuse it. So the edge, which checked the page's Host itself (guard.go), says
// which Host that was (frontField) and vouches for it with the account's host token (frontProofField): HMAC-SHA256(host token,
// "frostline-view front HOST UPSTREAM NONCE"), UPSTREAM the Host the edge gives the canvas server (-upstream-host), over that
// request's own nonce. The canvas server checks the mark with the same token and its own Host as UPSTREAM, and then signs the
// page's Host: a process that took the edge's upstream address and carries the mark to the canvas server, wherever that listens
// now, must give it the canvas server's own name, and the mark does not check.
//
// Nor does the edge send anything on a connection to the canvas server before that connection proved it reaches a holder of the
// host token (dial): its first request is the edge's own proof request, for UPSTREAM and a fresh nonce. A process on the edge's
// upstream address cannot answer it, so a page's token, its input and its proof requests never reach that process. The check is
// marked (edgeCheckField) so the canvas server counts it in a budget of the edge's own, not in the pages'.
//
// Without the token file the edge sends no mark and checks nothing: the proof names the canvas server's address, the page
// refuses it, and it sends its token nowhere (it fails closed). The edge reads the file once, at start. The edge takes all three
// fields off every request, so only its own values go on.
const (
	frontField      = "X-Frostline-Front"
	frontProofField = "X-Frostline-Front-Proof"
	edgeCheckField  = "X-Frostline-Edge-Check"
	maxTokenFile    = 4096 // a token is tens of bytes
	minToken        = 24   // live.py's read_token: a file holding less is no token
)

var proofNonce = regexp.MustCompile(`^[0-9a-f]{32}$`)

// readToken reads the account's host token as live.py's read_token does, more strictly: the file is no link (opened with
// O_NOFOLLOW) and no FIFO or device, it is this account's, nobody else may read or write it (no group or other bits), and it is
// small. It never makes one: live.py mints it.
func readToken(path string) (string, error) {
	fd, err := syscall.Open(path, syscall.O_RDONLY|syscall.O_NOFOLLOW|syscall.O_NONBLOCK|syscall.O_CLOEXEC, 0)
	if err != nil {
		if errors.Is(err, syscall.ELOOP) {
			return "", fmt.Errorf("%s is a link: name the file itself", path)
		}
		return "", fmt.Errorf("%s: %w", path, err)
	}
	f := os.NewFile(uintptr(fd), path)
	defer func() { _ = f.Close() }()
	var st syscall.Stat_t
	if err := syscall.Fstat(fd, &st); err != nil {
		return "", fmt.Errorf("%s: %w", path, err)
	}
	switch {
	case st.Mode&syscall.S_IFMT != syscall.S_IFREG:
		return "", fmt.Errorf("%s is not a regular file", path)
	case int(st.Uid) != os.Getuid():
		return "", fmt.Errorf("%s is owned by uid %d, not this account", path, st.Uid)
	case st.Mode&0o077 != 0:
		return "", fmt.Errorf("%s is open to its group or others (mode %o): chmod 600 it", path, st.Mode&0o777)
	case st.Size > maxTokenFile:
		return "", fmt.Errorf("%s is larger than a token file (%d bytes)", path, st.Size)
	}
	raw, err := io.ReadAll(io.LimitReader(f, maxTokenFile+1))
	if err != nil {
		return "", fmt.Errorf("%s: %w", path, err)
	}
	if len(raw) > maxTokenFile {
		return "", fmt.Errorf("%s is larger than a token file", path)
	}
	token := strings.TrimFunc(string(raw), pySpace)
	if len(token) < minToken {
		return "", fmt.Errorf("%s holds no token of %d characters or more", path, minToken)
	}
	if !bearer.MatchString("Bearer " + token) {
		return "", fmt.Errorf("%s holds a character that no token has (letters, digits and ._~+/- are a token's, and = at its end)", path)
	}
	return token, nil
}

// pySpace is what Python's str.strip takes off, so the edge keys its marks with the very string live.py does.
func pySpace(r rune) bool {
	return unicode.IsSpace(r) || r >= 0x1c && r <= 0x1f
}

// mac is HMAC-SHA256(token, words joined by spaces) in hex.
func mac(token []byte, words ...string) string {
	m := hmac.New(sha256.New, token)
	m.Write([]byte(strings.Join(words, " ")))
	return hex.EncodeToString(m.Sum(nil))
}

// frontMark is the value of frontProofField for a page's Host, the Host the edge gives the canvas server, and the nonce of the
// page's proof request.
func frontMark(token []byte, host, upstream, nonce string) string {
	return mac(token, "frostline-view front", host, upstream, nonce)
}

// keyID is the id a proof request names a token by, as live.py's key_id and the page make it.
func keyID(token []byte) string { return mac(token, "frostline-view id")[:16] }

// upstreamName is the Host the edge gives the canvas server, as the canvas server reads it.
func (s *server) upstreamName() string { return strings.ToLower(strings.TrimSpace(s.upstreamHost)) }

// dial opens a connection to the canvas server. With the host token, it is first proven to reach a holder of that token
// (proveUpstream); one that is not is closed, with nothing else sent on it. Every connection the edge opens to the canvas
// server comes from here: a page's requests (conn) and the edge's own input posts (page.go).
func (s *server) dial(ctx context.Context) (net.Conn, error) {
	c, err := s.upstream(ctx)
	if err != nil || len(s.frontKey) == 0 {
		return c, err
	}
	if err := s.proveUpstream(c); err != nil {
		_ = c.Close()
		return nil, fmt.Errorf("the canvas server at %s did not prove it holds the token: %w", s.upstreamHost, err)
	}
	return c, nil
}

// proveUpstream asks the canvas server on c for the proof of the host token for the Host the edge gives it and a fresh nonce,
// and checks the answer in constant time. Nothing may follow the answer: the connection is then the edge's to use.
func (s *server) proveUpstream(c net.Conn) error {
	_ = c.SetDeadline(time.Now().Add(headWait))
	defer func() { _ = c.SetDeadline(time.Time{}) }()
	var b [16]byte
	if _, err := rand.Read(b[:]); err != nil {
		return err
	}
	nonce, host := hex.EncodeToString(b[:]), s.upstreamName()
	if _, err := fmt.Fprintf(c, "GET /v1/proof?k=%s&n=%s HTTP/1.1\r\nHost: %s\r\n%s: %s\r\n\r\n", keyID(s.frontKey), nonce, s.upstreamHost,
		edgeCheckField, mac(s.frontKey, "frostline-view check", host, nonce)); err != nil {
		return err
	}
	from := bufio.NewReaderSize(c, 4096)
	reply, err := http.ReadResponse(from, nil)
	if err != nil {
		return err
	}
	body, err := io.ReadAll(io.LimitReader(reply.Body, 4096))
	_ = reply.Body.Close()
	if err != nil {
		return err
	}
	var said struct {
		Proof string `json:"proof"`
	}
	if reply.StatusCode != http.StatusOK || json.Unmarshal(body, &said) != nil {
		return fmt.Errorf("it answered %d", reply.StatusCode)
	}
	want := mac(s.frontKey, "frostline-view proof", host, nonce)
	if subtle.ConstantTimeCompare([]byte(said.Proof), []byte(want)) != 1 {
		return errors.New("its proof is not the token's")
	}
	if reply.Close || from.Buffered() != 0 {
		return errors.New("it did not keep the connection for the edge")
	}
	return nil
}

// proofNonceOf is the nonce of a GET /v1/proof request, as the canvas server reads it; "" for any other request, or a proof
// request whose nonce is not one (the canvas server refuses those itself).
func proofNonceOf(request *head) string {
	method, rest, _ := strings.Cut(request.first, " ")
	target, _, _ := strings.Cut(rest, " ")
	if method != "GET" || !strings.HasPrefix(target, "/") {
		return ""
	}
	u, err := url.ParseRequestURI(target)
	if err != nil || u.Path != "/v1/proof" {
		return ""
	}
	q, err := url.ParseQuery(u.RawQuery)
	if err != nil || len(q["n"]) != 1 || !proofNonce.MatchString(q["n"][0]) {
		return ""
	}
	return q["n"][0]
}

// vouch adds the front fields to raw (a rewritten request head) when it is a proof request and the edge holds the host token.
// host is the page's Host, which hostOK has answered.
func (s *server) vouch(raw []byte, request *head) []byte {
	if len(s.frontKey) == 0 {
		return raw
	}
	nonce := proofNonceOf(request)
	if nonce == "" {
		return raw
	}
	host := strings.ToLower(strings.TrimSpace(request.fields.Get("Host"))) // as hostOK, live.py and the page read it
	end := len(raw) - len("\r\n")                                          // the blank line that ends the head
	out := make([]byte, 0, len(raw)+160)
	out = append(out, raw[:end]...)
	out = append(out, frontField+": "+host+"\r\n"...)
	out = append(out, frontProofField+": "+frontMark(s.frontKey, host, s.upstreamName(), nonce)+"\r\n"...)
	return append(out, "\r\n"...)
}
