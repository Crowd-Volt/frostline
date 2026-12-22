// Package conditions makes one device run under conditions: a relay its connections go through, the device's own name lookups
// that lead there, a cap on its CPU, and the keeper that holds all of it and gives it back.
package conditions

import (
	"bytes"
	"encoding/binary"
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

// reader takes fields off the front of a TLS message; short says one ran past its end.
type reader struct {
	b     []byte
	short bool
}

func (r *reader) take(n int) []byte {
	if r.short || n > len(r.b) {
		r.short = true
		return nil
	}
	out := r.b[:n]
	r.b = r.b[n:]
	return out
}

func (r *reader) number(size int) int {
	var whole [4]byte
	copy(whole[4-size:], r.take(size))
	return int(binary.BigEndian.Uint32(whole[:]))
}

// serverName reads the server_name extension (RFC 6066) of a ClientHello, which may span several records.
func serverName(first []byte) (string, bool) {
	var hello []byte
	records := &reader{b: first}
	cut := false
	for len(records.b) > 0 {
		kind := records.number(1)
		records.take(2)
		body := records.b
		size := records.number(2)
		if records.short {
			cut = true
			break
		}
		if kind != 22 {
			break
		}
		if part := records.take(size); part != nil {
			hello = append(hello, part...)
			continue
		}
		hello = append(hello, body[min(2, len(body)):]...)
		cut = true
		break
	}
	r := &reader{b: hello}
	if kind := r.number(1); !r.short && kind != 1 { // not a ClientHello
		return "", false
	}
	r.take(3 + 2 + 32) // length, version, random
	r.take(r.number(1))
	r.take(r.number(2))
	r.take(r.number(1))
	r.take(2) // the extensions' length
	for !r.short && len(r.b) > 0 {
		kind, size := r.number(2), r.number(2)
		body := r.take(size)
		if r.short {
			break
		}
		if kind != 0 {
			continue
		}
		names := &reader{b: body}
		names.take(2)
		for !names.short && len(names.b) > 0 {
			if kind, name := names.number(1), names.take(names.number(2)); kind == 0 && name != nil {
				return cleanHost(string(name)), false
			}
		}
		return "", false
	}
	return "", (cut || r.short) && len(first) < sniffMax
}
