package arbiter

import (
	"bufio"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net"
	"time"
)

// leaseWait bounds the service's answer to a lease's activation: it writes the box's firewall.
const leaseWait = 25 * time.Second

var errNoListener = errors.New("the namespace service gave no listener")

// Lease is a forward lease (ARBITER.md, `forward.lease`): the listener on DEVICE's own address that receives what the device dials
// at a port. It lasts as long as this process; the service ends it earlier when its rules are gone.
type Lease struct {
	Listener net.Listener
	conn     *Conn
	// Addr is the device's address, the same for every lease of the device.
	Addr string
	Port int
}

// Lease asks for the listener of port on device's address ("" is the device with no name) and has the service admit the device to it.
func (c *Client) Lease(ctx context.Context, device, id string, port int) (*Lease, error) {
	conn, err := Dial(ctx, c.Socket)
	if err != nil {
		return nil, err
	}
	fields := Fields{"id": String(id), "port": Int(port), "localhost": Bool(false)}
	if device != "" {
		fields["device"] = String(device)
	}
	reply, err := conn.Call(ctx, "forward.lease", fields)
	if err != nil {
		_ = conn.Close()
		return nil, err
	}
	defer reply.Close()
	lease := &Lease{conn: conn, Port: port}
	lease.Addr, _ = reply.String("addr")
	if len(reply.FDs) != 1 {
		_ = conn.Close()
		return nil, errNoListener
	}
	if lease.Listener, err = net.FileListener(reply.FDs[0]); err != nil {
		_ = conn.Close()
		return nil, fmt.Errorf("%w: %w", errNoListener, err)
	}
	if err := conn.activate(); err != nil {
		lease.Close()
		return nil, err
	}
	return lease, nil
}

// activate has the service add the lease's rules: one byte out, one line back.
func (c *Conn) activate() error {
	_ = c.conn.SetDeadline(time.Now().Add(leaseWait))
	defer func() { _ = c.conn.SetDeadline(time.Time{}) }()
	if _, err := c.conn.Write([]byte("R")); err != nil {
		return fmt.Errorf("arbiter: forward.lease: %w", err)
	}
	line, err := bufio.NewReader(io.LimitReader(c.conn, 2048)).ReadBytes('\n')
	if err != nil {
		return fmt.Errorf("arbiter: forward.lease: %w", err)
	}
	var refused struct {
		Kind    string `json:"kind"`
		Message string `json:"message"`
	}
	if err := json.Unmarshal(line, &refused); err != nil {
		return fmt.Errorf("arbiter: forward.lease: %w: %w", ErrProtocol, err)
	}
	if refused.Kind != "" {
		return &Refusal{Op: "forward.lease", Code: CodeForward, Kind: refused.Kind, Message: refused.Message}
	}
	return nil
}

// Wait returns when the service ended the lease: its rules are gone, or it stopped.
func (l *Lease) Wait() {
	if l.conn == nil {
		select {}
	}
	_, _ = l.conn.conn.Read(make([]byte, 1))
}

// Close stops listening. The rules go when this process ends.
func (l *Lease) Close() {
	_ = l.Listener.Close()
	if l.conn != nil {
		_ = l.conn.Close()
	}
}

// HeldLease is a lease on a listener the caller made: what a test of a lease's holder is given.
func HeldLease(l net.Listener, addr string, port int) *Lease {
	return &Lease{Listener: l, Addr: addr, Port: port}
}
