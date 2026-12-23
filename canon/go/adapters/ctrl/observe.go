package ctrl

import (
	"context"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"net"
	"strings"
	"time"
)

// Epoch identifies one resident worker process.
type Epoch string

// SessionKey is the host-issued identity encoded in the socket name.
type SessionKey string

// Generation identifies the frames directory pinned by the resident worker.
type Generation uint64

// Identity identifies one resident control server and frame generation.
type Identity struct {
	Session    SessionKey `json:"session"`
	Epoch      Epoch      `json:"epoch"`
	Generation Generation `json:"generation"`
	Version    uint8      `json:"v"`
}

// Ping resolves the identity of the endpoint.
func (c Client) Ping(ctx context.Context) (Identity, error) {
	raw, err := c.Call(ctx, "ping", json.RawMessage("{}"))
	if err != nil {
		return Identity{}, err
	}
	return decodeIdentity(raw)
}

// Identify is Ping, and the client for the requests that follow: it knows what the server said it takes.
func (c Client) Identify(ctx context.Context) (Identity, Client, error) {
	raw, err := c.Call(ctx, "ping", json.RawMessage("{}"))
	if err != nil {
		return Identity{}, Client{}, err
	}
	identity, err := decodeIdentity(raw)
	c.takesFacts, c.takesLooks = err == nil && takesOf(raw).Facts >= 1, err == nil && takesOf(raw).Looks >= 1
	return identity, c, err
}

func decodeIdentity(raw json.RawMessage) (Identity, error) {
	var identity Identity
	if json.Unmarshal(raw, &identity) != nil || identity.Version != 2 || identity.Generation == 0 ||
		identity.Session == "" || len(identity.Epoch) != 32 || strings.ToLower(string(identity.Epoch)) != string(identity.Epoch) {
		return Identity{}, ErrProtocol
	}
	if _, decodeErr := hex.DecodeString(string(identity.Epoch)); decodeErr != nil {
		return Identity{}, ErrProtocol
	}
	return identity, nil
}

// Look is one read of the tree.
type Look struct {
	// Reader is the number of a reader that goes on where its last look stopped (ports.Observer.Search); 0: the look starts at the top.
	Reader uint32
	All    bool
	Hit    bool
}

// leastWait is the least that a tree request says its caller waits. In the last second of a wait a look of the whole screen or none is
// worth more than a piece of it.
const leastWait = time.Second

// Tree is a Look from the top of the screen.
func (c Client) Tree(ctx context.Context, expected Identity, all, hit bool) (json.RawMessage, error) {
	return c.Look(ctx, expected, Look{All: all, Hit: hit})
}

// Look requests an observer reply inside a known resident generation. It says how long the caller waits for it: the observer ends the
// look before that, with what it has read by then.
func (c Client) Look(ctx context.Context, expected Identity, look Look) (json.RawMessage, error) {
	params := struct {
		WaitMS int64  `json:"wait_ms,omitempty"`
		Reader uint32 `json:"reader,omitempty"`
		All    bool   `json:"all_nodes"`
		Hit    bool   `json:"hit"`
	}{All: look.All, Hit: look.Hit}
	if c.takesLooks || c.persistent != nil && c.persistent.looks.Load() {
		wait := callTimeout
		if end, ok := ctx.Deadline(); ok {
			wait = min(wait, max(leastWait, time.Until(end)))
		}
		params.WaitMS, params.Reader = wait.Milliseconds(), look.Reader
	}
	payload, err := json.Marshal(params)
	if err != nil {
		return nil, fmt.Errorf("encode tree query: %w", err)
	}
	return c.fenced(ctx, expected, "tree", payload)
}

// PresentWait blocks until the presentation count changes or the bounded
// resident wait times out. A nil count means timeout.
func (c Client) PresentWait(ctx context.Context, expected Identity, after uint64, timeoutMS uint16) (*uint64, error) {
	if timeoutMS < 1 || timeoutMS > 1000 {
		return nil, ErrProtocol
	}
	payload, err := json.Marshal(struct {
		After     uint64 `json:"after"`
		TimeoutMS uint16 `json:"timeout_ms"`
	}{After: after, TimeoutMS: timeoutMS})
	if err != nil {
		return nil, fmt.Errorf("encode present wait: %w", err)
	}
	raw, err := c.fenced(ctx, expected, "present_wait", payload)
	if err != nil {
		return nil, err
	}
	var result map[string]json.RawMessage
	if json.Unmarshal(raw, &result) != nil || len(result) != 1 || result["count"] == nil {
		return nil, ErrProtocol
	}
	var count *uint64
	if json.Unmarshal(result["count"], &count) != nil || count != nil && *count == 0 {
		return nil, ErrProtocol
	}
	return count, nil
}

func (c Client) fenced(ctx context.Context, expected Identity, method string, payload json.RawMessage) (json.RawMessage, error) {
	if !validRequest(method, payload) {
		return nil, ErrProtocol // refuse before dialing or pinging anything
	}
	switch {
	case c.persistent != nil:
		return c.persistentFence(ctx, expected, method, payload)
	case c.SingleConnectionFence:
		// A one-shot fenced read is a short-lived persistent client: one
		// connection, one unit, then it is retired.
		once := NewPersistent(c.Dial)
		once.Facts, once.takesFacts, once.takesLooks = c.Facts, c.takesFacts, c.takesLooks
		defer once.Retire()
		return once.persistentFence(ctx, expected, method, payload)
	}
	before, err := c.Ping(ctx)
	if err != nil {
		return nil, err
	}
	if before != expected {
		return nil, ErrStale
	}
	result, callErr := c.Call(ctx, method, payload)
	after, err := c.Ping(ctx)
	if err != nil {
		return nil, err
	}
	if after != expected {
		return nil, ErrStale
	}
	return result, callErr
}

// persistentFence pings, makes the request and pings again on the reusable
// connection, as one unit under its permit. Both pings must report expected.
// A connection dialed for this unit has just been identified, so its leading
// ping is the one that dialed it. One deadline covers the whole unit: the
// per-request mode gave each call its own, but a fenced read is one unit.
func (c Client) persistentFence(ctx context.Context, expected Identity, method string, payload json.RawMessage) (json.RawMessage, error) {
	bounded, cancel := context.WithTimeout(ctx, callTimeout)
	defer cancel()
	return c.withPersistent(bounded, "fence", func(conn net.Conn, next func() uint64, fresh bool) (json.RawMessage, error) {
		if fresh {
			if c.persistent.identity != expected {
				return nil, ErrStale
			}
		} else if err := checkIdentity(conn, next(), expected, c.facts(ctx)); err != nil {
			return nil, err
		}
		result, callErr := exchangeFrame(conn, next(), method, payload, c.facts(ctx))
		var remote *RemoteError
		if callErr != nil && !errors.As(callErr, &remote) {
			// The transport failed: the connection is dead, and a trailing ping
			// would only replace the cause with its own error.
			return nil, callErr
		}
		if err := checkIdentity(conn, next(), expected, c.facts(ctx)); err != nil {
			return nil, err
		}
		return result, callErr
	})
}

func checkIdentity(conn net.Conn, id uint64, expected Identity, facts json.RawMessage) error {
	raw, err := exchangeFrame(conn, id, "ping", json.RawMessage("{}"), facts)
	if err != nil {
		return err
	}
	identity, err := decodeIdentity(raw)
	if err != nil {
		return err
	}
	if identity != expected {
		return ErrStale
	}
	return nil
}
