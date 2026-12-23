package ctrl

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"net"
	"sync/atomic"
	"time"
)

// The receiver closes idle sockets after five seconds. Reconnect before its
// deadline and leave a margin for scheduling and the last reply on the wire.
const reuseWindow = 4 * time.Second
const maxSequence = 1<<53 - 1

// unitIDs is the most request IDs one unit of work takes (a fenced read: ping, request, ping).
// A connection is reused only while a whole unit fits under maxSequence.
const unitIDs = 3

type persistentConn struct {
	permit   chan struct{}
	conn     net.Conn
	last     time.Time
	identity Identity
	id       uint64
	retired  bool
	// dropped is the pool's word that it no longer keeps this client: the connection closes when no unit holds it, and a
	// unit that still uses the client dials its own. It says nothing about the device, so it is never stale.
	dropped atomic.Bool
	// plans is whether the last ping on this connection said the server takes "plan". It is not part of the identity: the
	// device broker rebuilds identities from its caller's members.
	plans atomic.Bool
	// facts is whether the last ping on this connection said the server takes the session's facts with a request.
	facts atomic.Bool
	// looks is whether the last ping on this connection said the server takes wait_ms and reader with a tree request.
	looks atomic.Bool
}

// TakesPlans reports whether the server of this persistent client takes "plan", as of its last ping. One started before
// the method existed closes the connection on it with no reply, which would read as an input whose outcome is unknown.
func (c Client) TakesPlans() bool { return c.persistent != nil && c.persistent.plans.Load() }

// pinged reads the identity a ping answered, and what the server said it takes.
func (p *persistentConn) pinged(raw json.RawMessage) (err error) {
	p.identity, err = decodeIdentity(raw)
	says := takesOf(raw)
	p.plans.Store(err == nil && says.Plan >= 1)
	p.facts.Store(err == nil && says.Facts >= 1)
	p.looks.Store(err == nil && says.Looks >= 1)
	return err
}

// takes is what a ping says the server takes beyond the protocol's first requests, each with its version.
type takes struct {
	Plan  uint8 `json:"plan"`
	Facts uint8 `json:"facts"`
	Looks uint8 `json:"looks"`
}

func takesOf(raw json.RawMessage) (says takes) {
	if json.Unmarshal(raw, &says) != nil {
		return takes{}
	}
	return says
}

// NewPersistent serializes exchanges on one authenticated connection. The
// returned client must be retired when its trusted endpoint is replaced.
// Fenced reads (Tree, PresentWait) run their leading ping, request and
// trailing ping as one unit on that connection.
func NewPersistent(dial Dial) Client {
	return Client{Dial: dial, persistent: &persistentConn{permit: make(chan struct{}, 1)}}
}

// Bind requires the same receiver identity if a persistent connection needs
// to reconnect before issuing a request.
func (c Client) Bind(identity Identity) Client {
	c.expected = &identity
	return c
}

// bound is the identity Bind named, the zero one when there is none.
func (c Client) bound() Identity {
	if c.expected == nil {
		return Identity{}
	}
	return *c.expected
}

// ConnectedIdentity returns the identity of the server on the reusable connection now. Connecting authenticates the peer
// and reads its identity; a connection that is reused is pinged again, because what answers on it may have changed since it
// last did: a relaunch keeps the supervisor and its open connection and moves it to the next generation, and a replaced server
// keeps the endpoint. A call bound to the identity the connection remembered is refused as stale (lab 4 12-16: the first tap
// after relaunch and wait, 18 of 20 rounds, whenever it came within the reuse window). A reused connection that no longer
// answers is dialed again, once.
func (c Client) ConnectedIdentity(ctx context.Context) (Identity, error) {
	if c.persistent == nil {
		return c.Ping(ctx)
	}
	ctx, cancel := context.WithTimeout(ctx, callTimeout)
	defer cancel()
	p := c.persistent
	if err := p.acquire(ctx); err != nil {
		return Identity{}, err
	}
	defer p.release()
	for attempt := 0; ; attempt++ {
		fresh, err := c.connect(ctx)
		if err != nil {
			return Identity{}, err
		}
		if fresh {
			return p.identity, nil
		}
		p.id++
		raw, err := exchange(ctx, p.conn, p.id, "ping", json.RawMessage("{}"), c.facts(ctx))
		if err == nil {
			err = p.pinged(raw)
		}
		if err == nil {
			p.last = time.Now()
			return p.identity, nil
		}
		p.disconnect()
		if attempt > 0 || ctx.Err() != nil {
			return Identity{}, fmt.Errorf("ping device control: %w", err)
		}
	}
}

// Retire releases the connection and prevents its endpoint being dialed again.
func (c Client) Retire() {
	p := c.persistent
	if p == nil {
		return
	}
	p.permit <- struct{}{}
	defer p.release()
	p.retired = true
	p.disconnect()
}

func (p *persistentConn) acquire(ctx context.Context) error {
	select {
	case p.permit <- struct{}{}:
		if err := ctx.Err(); err != nil {
			p.release()
			return fmt.Errorf("wait for device control: %w", err)
		}
		return nil
	case <-ctx.Done():
		return fmt.Errorf("wait for device control: %w", ctx.Err())
	}
}

func (p *persistentConn) release() {
	if p.dropped.Load() {
		p.disconnect()
	}
	<-p.permit
}

// Drop closes the connection as soon as no unit holds it, and keeps the client usable: a call that still holds it dials again
// for its next unit and is held to the same identity. The pool drops a client to bound its sockets, which says nothing about the
// device; Retire is for a replaced endpoint (lab 6 12-16: retiring the least recently used of 17 pooled clients while its
// call ran failed 199 of 800 taps stale-session at 20 busy devices, 865 of 960 at 24).
func (c Client) Drop() {
	p := c.persistent
	if p == nil {
		return
	}
	p.dropped.Store(true)
	select {
	case p.permit <- struct{}{}:
		p.release()
	default: // a unit holds the connection: its release closes it
	}
}

func (p *persistentConn) disconnect() {
	if p.conn != nil {
		_ = p.conn.Close()
		p.conn = nil
	}
	p.identity = Identity{}
}

// connect makes sure a usable connection exists. It reports whether it dialed
// one, in which case its identity was read by the ping that just ran.
func (c Client) connect(ctx context.Context) (bool, error) {
	p := c.persistent
	if p.retired || c.Dial == nil {
		return false, ErrStale
	}
	if p.conn != nil && time.Since(p.last) < reuseWindow && p.id+unitIDs <= maxSequence {
		return false, nil
	}
	p.disconnect()
	conn, err := c.Dial(ctx)
	if err != nil {
		return false, fmt.Errorf("dial device control: %w", err)
	}
	p.conn = conn
	p.id = 1
	p.facts.Store(false) // what an earlier connection's server said is not this one's word
	raw, err := exchange(ctx, p.conn, p.id, "ping", json.RawMessage("{}"), c.facts(ctx))
	if err == nil {
		err = p.pinged(raw)
	}
	if err != nil {
		p.disconnect()
		return false, err
	}
	p.last = time.Now()
	return true, nil
}

func (c Client) persistentCall(ctx context.Context, limit time.Duration, method string, params json.RawMessage) (json.RawMessage, error) {
	ctx, cancel := context.WithTimeout(ctx, limit)
	defer cancel()
	return c.withPersistent(ctx, method, func(conn net.Conn, next func() uint64, _ bool) (json.RawMessage, error) {
		return exchangeFrame(conn, next(), method, params, c.facts(ctx))
	})
}

// withPersistent runs one unit of work on the reusable connection while holding
// its permit, so nothing else is on the wire. The unit takes request IDs from
// next as it sends, and is told whether the connection was dialed for it. A
// lost reply or a transport failure drops the connection, so a request is never
// replayed on a new one.
func (c Client) withPersistent(ctx context.Context, method string, run func(conn net.Conn, next func() uint64, fresh bool) (json.RawMessage, error)) (json.RawMessage, error) {
	p := c.persistent
	if err := p.acquire(ctx); err != nil {
		return nil, err
	}
	defer p.release()
	fresh, err := c.connect(ctx)
	if err != nil {
		return nil, err
	}
	if bound := c.bound(); bound != (Identity{}) && bound != p.identity {
		return nil, ErrStale
	}
	next := func() uint64 { p.id++; return p.id }
	// A panic inside the unit (the service recovers it above) must not leave the connection open in the
	// middle of a frame: the next unit would read the rest of it.
	settled := false
	defer func() {
		if !settled {
			p.disconnect()
		}
	}()
	raw, err := withDeadline(ctx, p.conn, func() (json.RawMessage, error) { return run(p.conn, next, fresh) })
	if err == nil && method == "ping" {
		err = p.pinged(raw)
	}
	var remote *RemoteError
	switch {
	case ctx.Err() != nil:
		p.disconnect()
	case err == nil:
		p.last = time.Now()
	case errors.As(err, &remote) && remote.Code != "stale-epoch" && remote.Code != "stale-session":
		p.last = time.Now()
	default:
		p.disconnect()
	}
	settled = true
	return raw, err
}
