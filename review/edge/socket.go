package main

import (
	"bufio"
	"crypto/sha1" //nolint:gosec // RFC 6455 names it: it proves the handshake was read, and keeps no secret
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

// The server side of a WebSocket (RFC 6455), as far as this page needs one: whole messages, small ones from the page.

const (
	opText    = 1
	opBinary  = 2
	opClose   = 8
	opPing    = 9
	opPong    = 10
	maxSaid   = 8 << 10  // one message of the page's
	maxTold   = 64 << 10 // one message to the page
	talkLimit = 10 * time.Second
	pingEvery = 10 * time.Second // a browser answers a ping by itself, also in a tab nobody looks at
	idleLimit = 30 * time.Second // a connection that said nothing for this long ends
)

type socket struct {
	conn  net.Conn
	from  *bufio.Reader
	link  *link
	heard func() // each frame the page sends, a pong too: its stream is not idle
	said  func() // told of each frame the page sends, a pong too: it is there
	buf   []byte
	mu    sync.Mutex
}

var (
	errSocket = errors.New("a WebSocket this page does not open, or a frame it does not send")
	errOrigin = errors.New("a WebSocket asked for by another site")
)

// upgrade answers the page's request for a WebSocket. A browser lets any site open one to any address, so the request must come
// from a page of this very host, or of origin (the review page's, as live.py's --origin; "" for none). It proves nothing more:
// what the connection is for is said in its first message, with a token.
func upgrade(c net.Conn, from *bufio.Reader, request *head, origin string) (*socket, error) {
	if asked, host := request.fields.Get("Origin"), request.fields.Get("Host"); host == "" || asked != "http://"+host && asked != "https://"+host && (origin == "" || asked != origin) {
		_, _ = io.WriteString(c, "HTTP/1.1 403 "+http.StatusText(http.StatusForbidden)+"\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")
		return nil, errOrigin
	}
	key := request.fields.Get("Sec-Websocket-Key")
	if !strings.EqualFold(request.fields.Get("Upgrade"), "websocket") || request.fields.Get("Sec-Websocket-Version") != "13" || key == "" {
		_, _ = io.WriteString(c, "HTTP/1.1 400 "+http.StatusText(http.StatusBadRequest)+"\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")
		return nil, errSocket
	}
	sum := sha1.Sum([]byte(key + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11")) //nolint:gosec // as above
	_, err := io.WriteString(c, "HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\nSec-WebSocket-Accept: "+
		base64.StdEncoding.EncodeToString(sum[:])+"\r\n\r\n")
	return &socket{conn: c, from: from, link: newLink(c)}, err
}

// next reads one message; a ping is answered on the way.
func (s *socket) next() ([]byte, error) {
	for {
		if s.conn != nil {
			_ = s.conn.SetReadDeadline(time.Now().Add(idleLimit))
		}
		var h [2]byte
		if _, err := io.ReadFull(s.from, h[:]); err != nil {
			return nil, err
		}
		op, size := h[0]&15, int(h[1]&127)
		if h[0]&0xf0 != 0x80 || h[1]&0x80 == 0 || size == 127 { // whole, masked, and not huge
			return nil, errSocket
		}
		if size == 126 {
			if _, err := io.ReadFull(s.from, h[:]); err != nil {
				return nil, err
			}
			size = int(binary.BigEndian.Uint16(h[:]))
		}
		if size > maxSaid {
			return nil, errSocket
		}
		raw := make([]byte, 4+size)
		if _, err := io.ReadFull(s.from, raw); err != nil {
			return nil, err
		}
		if s.heard != nil {
			s.heard()
		}
		body := raw[4:]
		for i := range body {
			body[i] ^= raw[i&3]
		}
		if s.said != nil {
			s.said()
		}
		switch op {
		case opText, opBinary:
			return body, nil
		case opPing:
			if err := s.write(opPong, body); err != nil {
				return nil, err
			}
		case opPong:
		case opClose:
			_ = s.write(opClose, nil)
			return nil, io.EOF
		default:
			return nil, errSocket
		}
	}
}

// write sends one message as one write, so a small one is one packet.
func (s *socket) write(op byte, parts ...[]byte) error {
	s.mu.Lock()
	defer s.mu.Unlock()
	size := 0
	for _, p := range parts {
		size += len(p)
	}
	if size > maxTold {
		return errSocket
	}
	s.buf = append(s.buf[:0], 0x80|op)
	switch {
	case size < 126:
		s.buf = append(s.buf, byte(size))
	case size < 1<<16:
		s.buf = append(s.buf, 126, byte(size>>8), byte(size))
	default:
		s.buf = append(s.buf, 127)
		s.buf = binary.BigEndian.AppendUint64(s.buf, uint64(size))
	}
	for _, p := range parts {
		s.buf = append(s.buf, p...)
	}
	_ = s.conn.SetWriteDeadline(time.Now().Add(talkLimit))
	_, err := s.conn.Write(s.buf)
	return err
}
