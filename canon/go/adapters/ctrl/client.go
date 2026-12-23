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
	maxRequest = 4 << 10
	// maxPlanRequest holds the "plan" method's steps: 8192 steps of 32 bytes in base64, and the envelope.
	maxPlanRequest = 8192*32*4/3 + maxRequest
	maxReply       = 8 << 20
	callTimeout    = 25 * time.Second
)

var (
	// ErrProtocol indicates a malformed control response.
	ErrProtocol = errors.New("invalid device control frame")
	// ErrStale indicates a changed control server epoch or generation.
	ErrStale = errors.New("device control session changed")
)

// Dial opens an authenticated host control connection for one session.
type Dial func(context.Context) (net.Conn, error)

// Facts reads the parts of the session record a control server goes by. Nil means they are not known here: the server asks.
type Facts func(context.Context) json.RawMessage

// Client talks to the resident worker. A client with only Dial opens one
// authenticated connection per request. NewPersistent reuses one connection.
type Client struct {
	Dial Dial
	// Facts is what the session store says of the session now. It goes along with every request to a server whose ping says it
	// takes it; a server that gets none asks the core for the record itself, with a call of its own for every request.
	Facts      Facts
	persistent *persistentConn
	expected   *Identity // Bind: nil for any
	// takesFacts is what the server of a client with only Dial said of Facts (Identify).
	takesFacts bool
	// takesLooks is the same of the members of a tree request that say who looks and how long it waits.
	takesLooks bool

	// SingleConnectionFence keeps one fenced read on a resident that accepts
	// multiple requests on the same authenticated socket. A persistent client
	// does this on its reusable connection.
	SingleConnectionFence bool
}

type request struct {
	Protocol string          `json:"jsonrpc"`
	Method   string          `json:"method"`
	Params   json.RawMessage `json:"params"`
	Session  json.RawMessage `json:"session,omitempty"`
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

// Error quotes both fields: they come from the guest side of the resident, so
// they must not carry terminal controls or forge the surrounding text.
func (e *RemoteError) Error() string {
	return fmt.Sprintf("resident control %q: %q", e.Code, e.Message)
}

// Call exchanges one version-2 request and returns its validated JSON object.
// The caller supplies method-specific encoding and validates result fields.
func (c Client) Call(ctx context.Context, method string, params json.RawMessage) (json.RawMessage, error) {
	return c.callWithin(ctx, callTimeout, method, params)
}

// callWithin is Call with its own time limit: a "plan" lasts as long as the input it plays.
func (c Client) callWithin(ctx context.Context, limit time.Duration, method string, params json.RawMessage) (json.RawMessage, error) {
	if !validRequest(method, params) || c.Dial == nil {
		return nil, ErrProtocol // refuse before dialing or authenticating anything
	}
	if c.persistent != nil {
		return c.persistentCall(ctx, limit, method, params)
	}
	return c.withConnection(ctx, limit, func(conn net.Conn) (json.RawMessage, error) {
		return exchangeFrame(conn, 1, method, params, c.facts(ctx))
	})
}

// facts are the session's facts for one request, read as it is sent; nil when this server is not known to take them.
func (c Client) facts(ctx context.Context) json.RawMessage {
	if c.Facts == nil || !c.takesFacts && (c.persistent == nil || !c.persistent.facts.Load()) {
		return nil
	}
	return c.Facts(ctx)
}

func (c Client) withConnection(ctx context.Context, limit time.Duration, run func(net.Conn) (json.RawMessage, error)) (json.RawMessage, error) {
	if c.Dial == nil {
		return nil, ErrProtocol
	}
	ctx, cancel := context.WithTimeout(ctx, limit)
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
	return run(conn)
}

// withDeadline binds an already authenticated connection to one unit of work:
// the context's deadline applies, and cancelling the context closes the
// connection so a blocked read returns.
func withDeadline(ctx context.Context, conn net.Conn, run func() (json.RawMessage, error)) (json.RawMessage, error) {
	stop := context.AfterFunc(ctx, func() { _ = conn.Close() })
	defer stop()
	deadline, _ := ctx.Deadline()
	if limitErr := conn.SetDeadline(deadline); limitErr != nil {
		return nil, fmt.Errorf("set device control deadline: %w", limitErr)
	}
	return run()
}

func exchange(ctx context.Context, conn net.Conn, id uint64, method string, params, facts json.RawMessage) (json.RawMessage, error) {
	return withDeadline(ctx, conn, func() (json.RawMessage, error) {
		return exchangeFrame(conn, id, method, params, facts)
	})
}

func exchangeFrame(conn net.Conn, id uint64, method string, params, facts json.RawMessage) (json.RawMessage, error) {
	if err := sendRequest(conn, id, method, params, facts); err != nil {
		return nil, err
	}
	var header [4]byte
	return readReply(conn, id, &header, 0)
}

func validRequest(method string, params json.RawMessage) bool {
	return object(params) && strictjson.Validate(params) == nil && method != ""
}

func sendRequest(conn net.Conn, id uint64, method string, params, facts json.RawMessage) error {
	if !validRequest(method, params) {
		return ErrProtocol
	}
	limit := maxRequest
	if method == "plan" {
		limit = maxPlanRequest
	}
	whole := request{Protocol: "2.0", Method: method, Params: params, Session: facts, ID: id, Version: 2}
	payload, err := json.Marshal(whole)
	if err == nil && len(payload) > limit && facts != nil { // the request alone may fit: the server then asks for the record itself
		whole.Session = nil
		payload, err = json.Marshal(whole)
	}
	if err != nil || len(payload) > limit {
		return ErrProtocol
	}
	var header [4]byte
	binary.BigEndian.PutUint32(header[:], uint32(len(payload))) //nolint:gosec // the limit is checked above
	frame := append(header[:], payload...)
	if n, writeErr := conn.Write(frame); writeErr != nil {
		return fmt.Errorf("send device control frame: %w", writeErr)
	} else if n != len(frame) {
		return fmt.Errorf("send device control frame: %w", io.ErrShortWrite)
	}
	return nil
}

func readReply(conn net.Conn, id uint64, header *[4]byte, start int) (json.RawMessage, error) {
	if _, readErr := io.ReadFull(conn, header[start:]); readErr != nil {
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
	return decodeReply(raw, id)
}

func object(raw []byte) bool {
	raw = bytes.TrimSpace(raw)
	return len(raw) > 1 && raw[0] == '{'
}

func decodeReply(raw []byte, id uint64) (json.RawMessage, error) {
	if strictjson.Validate(raw) != nil {
		return nil, ErrProtocol
	}
	var fields map[string]json.RawMessage
	if json.Unmarshal(raw, &fields) != nil || len(fields) != 3 || fields["jsonrpc"] == nil || fields["id"] == nil {
		return nil, ErrProtocol
	}
	var result reply
	if json.Unmarshal(raw, &result) != nil || result.Protocol != "2.0" || result.ID != id {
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
