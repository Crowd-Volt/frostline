// Package ctrl calls the host-owned resident device control socket.
package ctrl

import (
	"bytes"
	"context"
	"encoding/binary"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net"
	"time"

	"frostline/internal/strictjson"
)

const (
	maxRequest  = 4 << 10
	maxReply    = 8 << 20
	callTimeout = 25 * time.Second
)

var (
	// ErrProtocol indicates a malformed control response.
	ErrProtocol = errors.New("invalid device control frame")
	// ErrStale indicates a changed control server epoch or generation.
	ErrStale = errors.New("device control session changed")
)

// Dial opens an authenticated host control connection for one session.
type Dial func(context.Context) (net.Conn, error)

// Client talks to the resident worker. Each request opens one authenticated
// connection, allowing callers to use a Client concurrently.
type Client struct {
	Dial Dial
}

type request struct {
	Protocol string          `json:"jsonrpc"`
	Method   string          `json:"method"`
	Params   json.RawMessage `json:"params"`
	ID       uint64          `json:"id"`
	Version  uint8           `json:"v"`
}

type reply struct {
	Failure  *RemoteError    `json:"error"`
	Protocol string          `json:"jsonrpc"`
	Result   json.RawMessage `json:"result"`
	ID       uint64          `json:"id"`
}

// RemoteError is a fault reported by the resident worker.
type RemoteError struct {
	Code    string          `json:"code"`
	Message string          `json:"message"`
	Data    json.RawMessage `json:"data"`
}

func (e *RemoteError) Error() string { return e.Code + ": " + e.Message }

// Call exchanges one version-2 request and returns its validated JSON object.
// The caller supplies method-specific encoding and validates result fields.
func (c Client) Call(ctx context.Context, method string, params json.RawMessage) (json.RawMessage, error) {
	if !object(params) || strictjson.Validate(params) != nil || method == "" || c.Dial == nil {
		return nil, ErrProtocol
	}
	payload, err := json.Marshal(request{Protocol: "2.0", Method: method, Params: params, ID: 1, Version: 2})
	if err != nil || len(payload) > maxRequest {
		return nil, ErrProtocol
	}
	ctx, cancel := context.WithTimeout(ctx, callTimeout)
	defer cancel()
	conn, err := c.Dial(ctx)
	if err != nil {
		return nil, fmt.Errorf("dial device control: %w", err)
	}
	defer conn.Close() //nolint:errcheck // the one request has finished
	stop := context.AfterFunc(ctx, func() { _ = conn.Close() })
	defer stop()
	deadline, _ := ctx.Deadline()
	if limitErr := conn.SetDeadline(deadline); limitErr != nil {
		return nil, fmt.Errorf("set device control deadline: %w", limitErr)
	}
	var header [4]byte
	binary.BigEndian.PutUint32(header[:], uint32(len(payload))) //nolint:gosec // maxRequest checked above
	frame := append(header[:], payload...)
	if n, writeErr := conn.Write(frame); writeErr != nil {
		return nil, fmt.Errorf("send device control frame: %w", writeErr)
	} else if n != len(frame) {
		return nil, fmt.Errorf("send device control frame: %w", io.ErrShortWrite)
	}
	if _, readErr := io.ReadFull(conn, header[:]); readErr != nil {
		return nil, fmt.Errorf("read device control header: %w", readErr)
	}
	size := binary.BigEndian.Uint32(header[:])
	if size == 0 || size > maxReply {
		return nil, ErrProtocol
	}
	raw := make([]byte, size)
	if _, readErr := io.ReadFull(conn, raw); readErr != nil {
		return nil, fmt.Errorf("read device control reply: %w", readErr)
	}
	return decodeReply(raw)
}

func object(raw []byte) bool {
	raw = bytes.TrimSpace(raw)
	return len(raw) > 1 && raw[0] == '{'
}

func decodeReply(raw []byte) (json.RawMessage, error) {
	if strictjson.Validate(raw) != nil {
		return nil, ErrProtocol
	}
	var fields map[string]json.RawMessage
	if json.Unmarshal(raw, &fields) != nil || len(fields) != 3 || fields["jsonrpc"] == nil || fields["id"] == nil {
		return nil, ErrProtocol
	}
	var result reply
	if json.Unmarshal(raw, &result) != nil || result.Protocol != "2.0" || result.ID != 1 {
		return nil, ErrProtocol
	}
	if fields["error"] != nil && result.Failure != nil && result.Failure.Code != "" && object(result.Failure.Data) {
		return nil, result.Failure
	}
	if fields["result"] == nil || !object(result.Result) {
		return nil, ErrProtocol
	}
	return result.Result, nil
}
