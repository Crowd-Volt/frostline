package ctrl

import (
	"context"
	"encoding/hex"
	"encoding/json"
	"fmt"
	"strings"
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

// Tree requests an observer reply inside a known resident generation.
func (c Client) Tree(ctx context.Context, expected Identity, all, hit bool) (json.RawMessage, error) {
	payload, err := json.Marshal(struct {
		All bool `json:"all_nodes"`
		Hit bool `json:"hit"`
	}{All: all, Hit: hit})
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
