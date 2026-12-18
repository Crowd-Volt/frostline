package devicehub

import (
	"bufio"
	"crypto/sha1" // #nosec G505 -- RFC 6455 names SHA-1 for the accept key; it protects nothing
	"encoding/base64"
	"encoding/binary"
	"errors"
	"io"
	"net"
	"net/http"
	"strings"
	"sync"
	"time"
)

// WebSocket limits: a message larger than maxMessage ends the socket, as does one silent past wsSilence. The hub pings
// every wsPing, and a browser answers a ping by itself, so a socket that only watches stays open.
const (
	maxMessage = 8 << 10
	wsSilence  = 75 * time.Second
	wsPing     = 30 * time.Second
)

const wsGUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"

// WebSocket opcodes.
const (
	opContinuation = 0x0
	opText         = 0x1
	opBinary       = 0x2
	opClose        = 0x8
	opPing         = 0x9
	opPong         = 0xA
)

var errNotWebSocket = errors.New("this route takes a WebSocket upgrade")

// wsAccept is the Sec-WebSocket-Accept answer to key.
func wsAccept(key string) string {
	sum := sha1.Sum([]byte(key + wsGUID)) // #nosec G401 -- RFC 6455's accept key
	return base64.StdEncoding.EncodeToString(sum[:])
}

func headerHas(h http.Header, name, token string) bool {
	for _, value := range h.Values(name) {
		for part := range strings.SplitSeq(value, ",") {
			if strings.EqualFold(strings.TrimSpace(part), token) {
				return true
			}
		}
	}
	return false
}

// wsConn is the server end of one WebSocket: binary messages out, whole unfragmented messages in.
type wsConn struct {
	conn net.Conn
	r    *bufio.Reader
	mu   sync.Mutex // one writer at a time
}

// upgrade answers a WebSocket handshake and takes the connection from the HTTP server.
func upgrade(w http.ResponseWriter, r *http.Request) (*wsConn, error) {
	key := r.Header.Get("Sec-WebSocket-Key")
	raw, err := base64.StdEncoding.DecodeString(key)
	if r.Method != http.MethodGet || !headerHas(r.Header, "Connection", "upgrade") || !headerHas(r.Header, "Upgrade", "websocket") ||
		r.Header.Get("Sec-WebSocket-Version") != "13" || err != nil || len(raw) != 16 {
		return nil, errNotWebSocket
	}
	hijacker, ok := w.(http.Hijacker)
	if !ok {
		return nil, errors.New("the connection cannot be taken over")
	}
	conn, rw, err := hijacker.Hijack()
	if err != nil {
		return nil, err
	}
	_ = conn.SetDeadline(time.Time{})
	answer := "HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\nSec-WebSocket-Accept: " +
		wsAccept(key) + "\r\n\r\n"
	_ = conn.SetWriteDeadline(time.Now().Add(writeWithin))
	if _, err := conn.Write([]byte(answer)); err != nil {
		_ = conn.Close()
		return nil, err
	}
	return &wsConn{conn: conn, r: rw.Reader}, nil
}

// writeFrame writes one unfragmented, unmasked frame (a server never masks).
func (c *wsConn) writeFrame(op byte, payload []byte) error {
	head := make([]byte, 2, 10)
	head[0] = 0x80 | op
	switch n := len(payload); {
	case n < 126:
		head[1] = byte(n)
	case n <= 0xffff:
		head[1] = 126
		head = binary.BigEndian.AppendUint16(head, uint16(n)) // #nosec G115 -- checked above
	default:
		head[1] = 127
		head = binary.BigEndian.AppendUint64(head, uint64(n))
	}
	c.mu.Lock()
	defer c.mu.Unlock()
	_ = c.conn.SetWriteDeadline(time.Now().Add(writeWithin))
	if _, err := c.conn.Write(append(head, payload...)); err != nil {
		return err
	}
	return nil
}

// errClosed is a close frame from the client, or a frame the hub refuses; the socket then ends.
var errClosed = errors.New("the WebSocket closed")

// readMessage returns the next data message, answering pings on the way. A frame from the client must be masked
// (RFC 6455 5.1), whole (no fragments) and at most maxMessage bytes; anything else ends the socket with a close frame.
func (c *wsConn) readMessage() ([]byte, error) {
	for {
		_ = c.conn.SetReadDeadline(time.Now().Add(wsSilence))
		var head [2]byte
		if _, err := io.ReadFull(c.r, head[:]); err != nil {
			return nil, err
		}
		fin, op, masked := head[0]&0x80 != 0, head[0]&0x0f, head[1]&0x80 != 0
		if head[0]&0x70 != 0 || !masked {
			return nil, c.refuse(1002)
		}
		size := uint64(head[1] & 0x7f)
		switch size {
		case 126:
			var ext [2]byte
			if _, err := io.ReadFull(c.r, ext[:]); err != nil {
				return nil, err
			}
			size = uint64(binary.BigEndian.Uint16(ext[:]))
		case 127:
			var ext [8]byte
			if _, err := io.ReadFull(c.r, ext[:]); err != nil {
				return nil, err
			}
			size = binary.BigEndian.Uint64(ext[:])
		}
		if size > maxMessage {
			return nil, c.refuse(1009)
		}
		var mask [4]byte
		if _, err := io.ReadFull(c.r, mask[:]); err != nil {
			return nil, err
		}
		payload := make([]byte, size)
		if _, err := io.ReadFull(c.r, payload); err != nil {
			return nil, err
		}
		for i := range payload {
			payload[i] ^= mask[i%4]
		}
		switch {
		case op == opClose:
			_ = c.writeFrame(opClose, nil)
			return nil, errClosed
		case op == opPing:
			if len(payload) > 125 || !fin {
				return nil, c.refuse(1002)
			}
			if err := c.writeFrame(opPong, payload); err != nil {
				return nil, err
			}
		case op == opPong:
		case !fin || op == opContinuation:
			return nil, c.refuse(1003)
		case op == opText || op == opBinary:
			return payload, nil
		default:
			return nil, c.refuse(1002)
		}
	}
}

func (c *wsConn) refuse(code uint16) error {
	_ = c.writeFrame(opClose, binary.BigEndian.AppendUint16(nil, code))
	return errClosed
}

func (c *wsConn) close() { _ = c.conn.Close() }
