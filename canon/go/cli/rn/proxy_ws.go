package rn

import (
	"bytes"
	"context"
	"crypto/sha1" // #nosec G505 -- the WebSocket accept key is defined as SHA-1 (RFC 6455)
	"encoding/base64"
	"encoding/binary"
	"io"
	"math"
	"net"
	"strconv"
	"sync/atomic"
	"time"
)

// maxPackagerFrame is the largest frame the front's own packager socket takes. Packager messages are a few hundred bytes, and
// anything that can open the Metro forward chooses the declared length, so a longer one ends the socket before it is read.
const maxPackagerFrame = 1 << 20

// wsGUID is the RFC 6455 accept-key constant.
const wsGUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"

func wsAccept(key []byte) []byte {
	sum := sha1.Sum(append(append([]byte(nil), key...), wsGUID...)) // #nosec G401 -- RFC 6455
	return []byte(base64.StdEncoding.EncodeToString(sum[:]))
}

// wsTextFrame is one unmasked text frame.
func wsTextFrame(payload []byte) []byte {
	n := len(payload)
	var head []byte
	switch {
	case n < 126:
		head = []byte{0x81, byte(n)}
	case n < 65536:
		head = binary.BigEndian.AppendUint16([]byte{0x81, 126}, uint16(n)) // #nosec G115 -- n < 65536
	default:
		head = binary.BigEndian.AppendUint64([]byte{0x81, 127}, uint64(n)) // #nosec G115 -- a length
	}
	return append(head, payload...)
}

// reloadMessage is json.dumps({'version': 2, 'method': 'reload'}); devMenuMessage is the packager's own "d" (Metro broadcasts
// {"version":2,"method":"devMenu"}): the app opens its dev menu.
// Through Metro's own socket the same two go compact.
const (
	reloadMessage   = `{"version": 2, "method": "reload"}`
	devMenuMessage  = `{"version": 2, "method": "devMenu"}`
	reloadUpstream  = `{"version":2,"method":"reload"}`
	devMenuUpstream = `{"version":2,"method":"devMenu"}`
)

// websocket is the front's own packager socket when Metro does not take the upgrade: it answers pings and closes, and
// holds /message sockets open for reloads. It returns how many frames came; a socket error ends it like the Python's
// raised OSError. A fragment, or a frame over maxPackagerFrame, closes the socket.
func (f *Front) websocket(conn net.Conn, first []byte, hdrs headers, rest []byte) (int, error) {
	key, _ := hdrs.get("sec-websocket-key")
	if _, err := conn.Write(append(append([]byte("HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\nSec-WebSocket-Accept: "),
		wsAccept(strip([]byte(key)))...), crlf2...)); err != nil {
		return 0, err
	}
	path := requestPath(first, "")
	sink := &wsSink{conn: conn, path: string(path)}
	if bytes.HasPrefix(path, []byte("/message")) {
		f.msMu.Lock()
		f.messageSockets[conn] = sink
		f.msMu.Unlock()
	}
	defer func() {
		f.msMu.Lock()
		delete(f.messageSockets, conn)
		f.msMu.Unlock()
	}()
	frames, buf := 0, rest
	for {
		var ok bool
		var err error
		if buf, ok, err = recvExact(conn, 2, buf); !ok {
			return frames, err
		}
		fin, op, ln := buf[0]&0x80 != 0, buf[0]&0x0f, uint64(buf[1]&0x7f)
		masked, hl := buf[1]&0x80 != 0, 2
		switch ln {
		case 126:
			if buf, ok, err = recvExact(conn, 4, buf); !ok {
				return frames, err
			}
			ln, hl = uint64(binary.BigEndian.Uint16(buf[2:4])), 4
		case 127:
			if buf, ok, err = recvExact(conn, 10, buf); !ok {
				return frames, err
			}
			ln, hl = binary.BigEndian.Uint64(buf[2:10]), 10
		}
		maskLen := 0
		if masked {
			maskLen = 4
		}
		switch {
		case !fin || op == 0:
			return frames, sink.close(1002) // protocol error: packager messages are never fragmented
		case ln > maxPackagerFrame:
			return frames, sink.close(1009) // message too big
		}
		total := hl + maskLen + int(ln) // #nosec G115 -- bounded above
		if buf, ok, err = recvExact(conn, total, buf); !ok {
			return frames, err
		}
		mask := []byte{0, 0, 0, 0}
		if masked {
			mask = buf[hl : hl+4]
		}
		payload := make([]byte, int(ln)) // #nosec G115 -- bounded above
		for i, b := range buf[hl+maskLen : total] {
			payload[i] = b ^ mask[i%4]
		}
		buf = buf[total:]
		frames++
		switch op {
		case 0x9:
			pong := []byte{0x8a, 0x00}
			if len(payload) < 126 {
				pong = append([]byte{0x8a, byte(len(payload))}, payload...)
			}
			sink.mu.Lock()
			_, err = conn.Write(pong)
			sink.mu.Unlock()
			if err != nil {
				return frames, err
			}
		case 0x8:
			return frames, sink.close(1000)
		}
	}
}

// broadcast sends message on every /message socket the front holds: React Native's packager connection (/message) and
// expo-dev-launcher's (/message?role=ios). The app reloads through the dev launcher's socket (MEASURED: the RN socket alone is
// ignored), so both get it. It returns how many took it and how many there were; stat counts the ones sent.
func (f *Front) broadcast(message, stat string) (sent, held int) {
	frame := wsTextFrame([]byte(message))
	f.msMu.Lock()
	targets := make([]*wsSink, 0, len(f.messageSockets))
	for _, s := range f.messageSockets {
		targets = append(targets, s)
	}
	f.msMu.Unlock()
	for _, s := range targets {
		s.mu.Lock()
		_, err := s.conn.Write(frame)
		s.mu.Unlock()
		if err == nil {
			sent++
		}
	}
	f.count(kv{k: stat, v: sent})
	return sent, len(targets)
}

// relayCount is what one relayed direction carried, and when the app ended its side (Python's counter[2]: a time.time()
// value as float bits, 0 while it has not).
type relayCount struct {
	n     atomic.Int64
	ended atomic.Uint64
}

func (c *relayCount) endedAt() float64 { return math.Float64frombits(c.ended.Load()) }

// relay copies src to dst until src ends, then ends dst's write side. clock, when set, records when src ended.
func relay(src io.Reader, dst net.Conn, c *relayCount, clock func() float64) {
	defer closeWrite(dst)
	buf := make([]byte, 65536)
	for {
		k, err := src.Read(buf)
		if k > 0 {
			if _, werr := dst.Write(buf[:k]); werr != nil {
				return
			}
			c.n.Add(int64(k))
		}
		if err != nil {
			if err == io.EOF && clock != nil { //nolint:errorlint // io.Reader returns io.EOF itself
				c.ended.Store(math.Float64bits(clock()))
			}
			return
		}
	}
}

// joinWithin waits up to d for done (Python's thread.join(5)).
func joinWithin(done <-chan struct{}, d time.Duration) {
	t := time.NewTimer(d)
	defer t.Stop()
	select {
	case <-done:
	case <-t.C:
	}
}

// wsRelay carries a WebSocket to Metro when it takes the upgrade: false when it does not (the front's own socket answers).
func (f *Front) wsRelay(ctx context.Context, conn net.Conn, head, rest, first []byte) bool {
	up, err := f.upstreamConnect(ctx, 600*time.Second)
	if err != nil {
		return false
	}
	if _, err = up.Write(append(append(append([]byte(nil), head...), crlf2...), rest...)); err != nil {
		_ = up.Close()
		return false
	}
	up.timeout = 10 * time.Second
	rhead, body, ok, err := readHead(up)
	if err != nil || !ok || !bytes.Equal(nth(bytes.Split(firstLine(rhead), []byte(" ")), 1), []byte("101")) {
		_ = up.Close()
		return false
	}
	up.timeout = 0
	if _, err := conn.Write(append(append(append([]byte(nil), rhead...), crlf2...), body...)); err != nil {
		_ = up.Close()
		return false
	}
	f.noteDebugger(string(requestPath(first, "")))
	isMessage := bytes.HasPrefix(requestPath(first, ""), []byte("/message"))
	f.logMu.Lock()
	f.stats["ws_relayed"]++
	if isMessage {
		f.relayedMessage++
	}
	f.logMu.Unlock()
	var upward, down relayCount
	done := make(chan struct{})
	go func() {
		defer close(done)
		relay(conn, up, &upward, nil)
	}()
	relay(up, conn, &down, nil)
	joinWithin(done, 5*time.Second)
	_ = up.Close()
	f.logMu.Lock()
	if isMessage {
		f.relayedMessage--
	}
	f.logMu.Unlock()
	f.log("ws relayed "+latin1(first, 120)+" up="+strconv.FormatInt(upward.n.Load(), 10)+" down="+strconv.FormatInt(down.n.Load(), 10), false)
	return true
}

func firstLine(b []byte) []byte {
	line, _, _ := bytes.Cut(b, crlf)
	return line
}

// nth is list[i:i+1] as one element (nil when absent).
func nth(list [][]byte, i int) []byte {
	if i < len(list) {
		return list[i]
	}
	return nil
}

// upstreamReload asks a real Metro to reload its own clients: POST /reload.
func (f *Front) upstreamReload() bool {
	up, err := f.upstreamConnect(f.base, 10*time.Second)
	if err != nil {
		return false
	}
	defer func() { _ = up.Close() }()
	if _, err = up.Write([]byte("POST /reload HTTP/1.1\r\nHost: " + f.UpstreamName() + "\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")); err != nil {
		return false
	}
	answer, err := recv(up, 64)
	if err != nil {
		return false
	}
	return bytes.Equal(nth(bytes.Split(answer, []byte(" ")), 1), []byte("200"))
}

// upstreamBroadcast sends message through Metro's own message socket (a masked client frame), which Metro broadcasts to its
// clients.
func (f *Front) upstreamBroadcast(message string) bool {
	nonce := make([]byte, 16)
	if _, err := io.ReadFull(f.random, nonce); err != nil {
		return false
	}
	key := []byte(base64.StdEncoding.EncodeToString(nonce))
	accept := wsAccept(key)
	request := "GET /message HTTP/1.1\r\nHost: " + f.UpstreamName() + "\r\nUpgrade: websocket\r\n" +
		"Connection: Upgrade\r\nSec-WebSocket-Version: 13\r\n" +
		"Sec-WebSocket-Key: " + string(key) + "\r\n\r\n"
	up, err := f.upstreamConnect(f.base, 3*time.Second)
	if err != nil {
		return false
	}
	defer func() { _ = up.Close() }()
	if _, err = up.Write([]byte(request)); err != nil {
		return false
	}
	head, _, ok, err := readHead(up)
	if err != nil || !ok || len(head) == 0 || httpStatus(head) != 101 {
		return false
	}
	accepted := false
	for _, line := range bytes.Split(head, crlf)[1:] {
		name, value, _ := bytes.Cut(line, []byte(":"))
		if bytes.Equal(asciiLower(name), []byte("sec-websocket-accept")) && bytes.Equal(strip(value), accept) {
			accepted = true
			break
		}
	}
	if !accepted {
		return false
	}
	payload := []byte(message)
	mask := make([]byte, 4)
	if _, err = io.ReadFull(f.random, mask); err != nil {
		return false
	}
	frame := append([]byte{0x81, 0x80 | byte(len(payload))}, mask...)
	for i, b := range payload {
		frame = append(frame, b^mask[i%4])
	}
	_, err = up.Write(frame)
	return err == nil
}
