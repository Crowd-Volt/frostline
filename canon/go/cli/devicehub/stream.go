package devicehub

import (
	"context"
	"encoding/binary"
	"fmt"
	"io"
	"time"
)

// serve-sim's stream.avcc message kinds the hub writes.
const (
	kindSeed byte = 4 // a JPEG of the screen, painted while no H.264 has been decoded
	kindEnd  byte = 7 // the stream is over
)

// Picture stream timing (frame.gen) and limits.
const (
	restResend  = 300 * time.Millisecond
	idleResend  = 10 * time.Second
	writeWithin = 10 * time.Second
	maxStreams  = 4
)

// avccMessage is one stream.avcc message: [u32 big-endian length of kind and payload][kind][payload].
func avccMessage(kind byte, payload []byte) []byte {
	out := make([]byte, 5, 5+len(payload))
	binary.BigEndian.PutUint32(out, uint32(len(payload)+1)) // #nosec G115 -- a frame is at most maxFrameBytes
	out[4] = kind
	return append(out, payload...)
}

// mjpegBoundary is the multipart boundary of stream.mjpeg.
const mjpegBoundary = "frame"

// mjpegPart is one stream.mjpeg part.
func mjpegPart(jpeg []byte) []byte {
	head := fmt.Sprintf("--%s\r\nContent-Type: image/jpeg\r\nContent-Length: %d\r\n\r\n", mjpegBoundary, len(jpeg))
	out := make([]byte, 0, len(head)+len(jpeg)+2)
	out = append(out, head...)
	out = append(out, jpeg...)
	return append(out, "\r\n"...)
}

// picturePeer is where a picture stream writes: one HTTP response, flushed after each write and given writeWithin.
type picturePeer interface {
	write(b []byte) error
}

// pictures writes s's frames to peer until ctx ends, the session ends or a write fails: each generation of the newest
// frame once, so a slow viewer skips frames and never queues them, and, for avcc, an end message when the session ends.
// encode turns a frame into the bytes to write; end is the end message, nil for none.
func pictures(ctx context.Context, s *session, peer picturePeer, encode func([]byte) []byte, end []byte) error {
	var sent uint64
	for {
		f, changed, ended := s.newest()
		if len(f.jpeg) > 0 && f.gen != sent {
			if err := peer.write(encode(f.jpeg)); err != nil {
				return err
			}
			sent = f.gen
		}
		if ended {
			if end != nil {
				_ = peer.write(end)
			}
			return io.EOF
		}
		select {
		case <-ctx.Done():
			return ctx.Err()
		case <-s.ended:
		case <-changed:
		}
	}
}
