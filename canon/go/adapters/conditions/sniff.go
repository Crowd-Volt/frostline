// Package conditions makes one device run under conditions: a relay its connections go through, the device's own name lookups
// that lead there, a cap on its CPU, and the keeper that holds all of it and gives it back.
package conditions

import (
	"bytes"
	"crypto/tls"
	"errors"
	"io"
	"net"
	"strings"
)

// sniffMax is the most of a connection's first bytes that are looked at for the host it wants.
const sniffMax = 16 << 10

// hostOf is the host a connection's first bytes name: a TLS ClientHello's server name, or an HTTP/1 request's Host. more says the
// bytes so far are the start of either and do not hold it yet.
func hostOf(first []byte) (host string, more bool) {
	if len(first) == 0 {
		return "", true
	}
	if first[0] == 22 { // a TLS handshake record
		return serverName(first)
	}
	return httpHost(first)
}

func httpHost(first []byte) (string, bool) {
	head, _, whole := bytes.Cut(first, []byte("\r\n\r\n"))
	lines := bytes.Split(head, []byte("\r\n"))
	if len(lines) > 1 {
		for i, line := range lines[1:] {
			name, value, ok := bytes.Cut(line, []byte(":"))
			if ok && strings.EqualFold(string(bytes.TrimSpace(name)), "host") && (whole || i < len(lines)-2) {
				return cleanHost(string(bytes.TrimSpace(value))), false
			}
		}
	}
	method, _, _ := bytes.Cut(first, []byte(" ")) // a request line starts with one
	if len(method) > 16 || bytes.ContainsFunc(method, func(r rune) bool { return r < 'A' || r > 'Z' }) {
		return "", false
	}
	return "", !whole && len(first) < sniffMax
}

// cleanHost is a Host header's or a server name's host, without a port.
func cleanHost(text string) string {
	if host, _, err := net.SplitHostPort(text); err == nil {
		text = host
	}
	return strings.ToLower(strings.TrimSuffix(strings.Trim(text, "[]"), "."))
}

// flight is a connection that has its first bytes and no more.
type flight struct {
	net.Conn
	first *bytes.Reader
}

func (f flight) Read(b []byte) (int, error)  { return f.first.Read(b) } //nolint:wrapcheck // io.EOF is the answer
func (f flight) Write(b []byte) (int, error) { return len(b), nil }     // the alert that ends it

var errRead = errors.New("the ClientHello is read")

// serverName is the server name (SNI) of a ClientHello, by the standard library's own reading of it.
func serverName(first []byte) (string, bool) {
	name, whole := "", false
	err := tls.Server(flight{first: bytes.NewReader(first)}, &tls.Config{ //nolint:gosec // it never answers
		GetConfigForClient: func(hello *tls.ClientHelloInfo) (*tls.Config, error) {
			name, whole = hello.ServerName, true
			return nil, errRead
		},
	}).Handshake() //nolint:noctx // it has all the bytes it will read
	return cleanHost(name), !whole && (errors.Is(err, io.EOF) || errors.Is(err, io.ErrUnexpectedEOF)) && len(first) < sniffMax
}
