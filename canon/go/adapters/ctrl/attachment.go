package ctrl

import (
	"context"
	"encoding/json"
	"errors"
	"io"
	"net"
)

// ErrNoAttachment reports that the first byte arrived without an fd.
var ErrNoAttachment = errors.New("no control response attachment")

// ReceiveAttachment reads the first reply byte and any descriptor attached
// to it. The host implementation must check the descriptor's custody.
type ReceiveAttachment func(net.Conn, []byte) (io.ReadCloser, error)

// AttachmentExchange adds descriptor reception to the authenticated client.
func (c Client) AttachmentExchange(receive ReceiveAttachment) CaptureExchange {
	if receive == nil {
		return nil
	}
	return func(ctx context.Context, method string, params json.RawMessage) (json.RawMessage, io.ReadCloser, error) {
		var attachment io.ReadCloser
		roundTrip := func(conn net.Conn, id uint64) (json.RawMessage, error) {
			if sendErr := sendRequest(conn, id, method, params, c.facts(ctx)); sendErr != nil {
				return nil, sendErr
			}
			var header [4]byte
			var receiveErr error
			attachment, receiveErr = receive(conn, header[:1])
			if receiveErr != nil && !errors.Is(receiveErr, ErrNoAttachment) {
				return nil, receiveErr
			}
			return readReply(conn, id, &header, 1)
		}
		var reply json.RawMessage
		var err error
		if c.persistent != nil {
			// The capture shares the connection and its permit with every other
			// exchange of the persistent client, so nothing interleaves.
			bounded, cancel := context.WithTimeout(ctx, callTimeout)
			defer cancel()
			reply, err = c.withPersistent(bounded, method, func(conn net.Conn, next func() uint64, _ bool) (json.RawMessage, error) {
				return roundTrip(conn, next())
			})
		} else {
			reply, err = c.withConnection(ctx, callTimeout, func(conn net.Conn) (json.RawMessage, error) { return roundTrip(conn, 1) })
		}
		if err != nil && attachment != nil {
			_ = attachment.Close()
			return nil, nil, ErrProtocol
		}
		return reply, attachment, err
	}
}
