// Package lforward is the laptop end of `frostline forward`: the device reaches an address on the box, and the connection
// leaves from this machine to a target on this machine's allowlist. The box end is `forward agent` (frames on its standard
// streams, carried over HTTPS by serve's ForwardPipe); this package speaks those frames, bounds what one forward may hold,
// brings a dropped channel back, and keeps the state files `forward status` reads.
package lforward

import (
	"encoding/binary"
	"errors"
	"fmt"
	"io"
	"sync"
	"sync/atomic"
	"time"
)

// Frame types, in the order the box end numbers them (frostline_forward.py).
const (
	FrameHello byte = iota + 1
	FrameOpen
	FrameOpened
	FrameFail
	FrameData
	FrameEOF
	FrameClose
	FramePing
	FramePong
	FrameEvent
	FrameBye
)

const (
	headerSize = 9
	// MaxPayload is the largest frame either end sends or accepts.
	MaxPayload = 256 * 1024
	chunkSize  = 64 * 1024
	// failText is the most of a refusal's reason a FAIL frame carries.
	failText = 200
)

// ErrFrame reports a stream that broke the frame format.
var ErrFrame = errors.New("lforward: bad frame")

// Frame is one message of the stream.
type Frame struct {
	Payload []byte
	Conn    uint32
	Type    byte
}

// Mux reads and writes frames on one channel. Writes are whole frames under a lock; a read that the box makes larger than
// MaxPayload ends the channel.
type Mux struct {
	r      io.Reader
	w      io.Writer
	lastRx atomic.Int64
	mu     sync.Mutex
}

// NewMux wraps a channel's two ends.
func NewMux(r io.Reader, w io.Writer) *Mux {
	m := &Mux{r: r, w: w}
	m.lastRx.Store(time.Now().UnixNano())
	return m
}

// Send writes one frame.
func (m *Mux) Send(kind byte, conn uint32, payload []byte) error {
	if len(payload) > MaxPayload {
		return fmt.Errorf("%w: %d bytes", ErrFrame, len(payload))
	}
	buf := make([]byte, headerSize+len(payload))
	buf[0] = kind
	binary.BigEndian.PutUint32(buf[1:], conn)
	binary.BigEndian.PutUint32(buf[5:], uint32(len(payload))) // #nosec G115 -- bounded by MaxPayload above
	copy(buf[headerSize:], payload)
	m.mu.Lock()
	defer m.mu.Unlock()
	_, err := m.w.Write(buf)
	return err //nolint:wrapcheck // the stream's own error
}

// Recv reads one frame; io.EOF is a clean end.
func (m *Mux) Recv() (Frame, error) {
	var head [headerSize]byte
	if _, err := io.ReadFull(m.r, head[:]); err != nil {
		if errors.Is(err, io.ErrUnexpectedEOF) {
			return Frame{}, io.EOF
		}
		return Frame{}, err //nolint:wrapcheck // the stream's own error
	}
	kind, conn, size := head[0], binary.BigEndian.Uint32(head[1:5]), binary.BigEndian.Uint32(head[5:])
	if size > MaxPayload {
		return Frame{}, fmt.Errorf("%w: a %d byte frame", ErrFrame, size)
	}
	frame := Frame{Type: kind, Conn: conn, Payload: make([]byte, size)}
	if _, err := io.ReadFull(m.r, frame.Payload); err != nil {
		return Frame{}, io.EOF
	}
	m.lastRx.Store(time.Now().UnixNano())
	return frame, nil
}

// Silence is how long ago the last frame arrived.
func (m *Mux) Silence() time.Duration { return time.Since(time.Unix(0, m.lastRx.Load())) }
