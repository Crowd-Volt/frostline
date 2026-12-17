package session

import (
	"context"
	"fmt"
	"io"
	"os"
	"os/signal"
	"sync"
	"sync/atomic"
	"syscall"
	"time"
)

// Connection is one MCP connection's part in its session's keeping: an unused session (Record.Unused) gets its keeper at its
// first run (BeforeRun), and a connection that ran nothing ends its record as it leaves, with no teardown (Leave).
type Connection struct {
	Store  *Store
	Record *Record
	// Stderr is told when a keeper could not start: the session's device then stays up after a disconnect.
	Stderr io.Writer
	Client string
	Start  StartOptions
	left   sync.Once
	ran    atomic.Bool // a run was asked for: the record is never ended at the leaving without a teardown
	named  atomic.Bool // the record carries this connection's client (Record.Client)
}

// stopGrace is how long a stopped connection waits for its server to see the end of its input (serve closes it before its
// SIGTERM) before it leaves anyway: a client that signals its own server may keep the input open.
const stopGrace = 2 * time.Second

// Run serves the connection (serve, under a context a stop cancels, which stops a running tool call) and then leaves (Leave),
// whether its input ended or the process was told to stop (SIGTERM, SIGHUP, SIGINT): a stop no longer skips the end, which held a
// session the core had marked used for KeepHoldSeconds instead of its grace. A signal the process started with ignored (nohup's
// SIGHUP) stays ignored; a stopped server exits 0 after its leave, and a second signal (in the wait for the server or in the
// leave) ends it at once.
func (c *Connection) Run(ctx context.Context, pid int, serve func(context.Context) error) error {
	var stops []os.Signal
	for _, sig := range []os.Signal{syscall.SIGTERM, syscall.SIGHUP, syscall.SIGINT} {
		if !signal.Ignored(sig) {
			stops = append(stops, sig)
		}
	}
	stopped, stop := signal.NotifyContext(ctx, stops...)
	defer stop()
	served := make(chan error, 1)
	go func() { served <- serve(stopped) }()
	var err error
	select {
	case err = <-served:
	case <-stopped.Done():
		stop() // the signals' own action again: a second one does not wait for the server or the leave
		select {
		case <-served: // what a stop's cancelled tool call made of it is not this connection's failure
		case <-time.After(stopGrace):
		}
	}
	stop() // (again, for an input that ended: harmless)
	c.Leave(ctx, pid)
	return err
}

func (c *Connection) noKeeper(err error) {
	_, _ = fmt.Fprintf(c.Stderr, "frostline mcp: no keeper for session %s (%s): its device stays up after a disconnect; frostline --device %s down stops it\n",
		c.Record.ID, err, c.Record.DeviceName())
}

// Open starts the session's keeper, unless it is unused, and puts back the other sessions' keepers (StartKeepers).
func (c *Connection) Open(ctx context.Context) {
	if err := c.Store.StartKeepers(ctx, c.Record.ID, c.Client); err != nil {
		c.noKeeper(err)
	}
}

// BeforeRun marks the session used and starts its keeper before a run reaches the box (Use). Another connection of the
// session that left unused ended its record (LeaveUnused), which this one, still serving, writes again; an unreadable record is
// kept as it is (its claims), never written over. An error refuses the run.
func (c *Connection) BeforeRun(ctx context.Context) error {
	c.ran.Store(true)
	id := c.Record.ID
	for range 3 {
		if !c.Store.Has(id) {
			if _, err := c.Store.Resume(id, c.Record.Anon, c.Start); err != nil {
				return fmt.Errorf("session %s has no record and could not be written again: %w", id, err)
			}
		}
		_, keeperErr, err := c.Store.Use(ctx, id, c.Client)
		if err != nil {
			return fmt.Errorf("session %s could not be marked used: %w", id, err)
		}
		if keeperErr != nil {
			c.noKeeper(keeperErr)
		}
		if again := c.Store.Read(id); again != nil && !again.Unused {
			c.nameClient(ctx)
			return nil
		}
	}
	return fmt.Errorf("session %s could not be marked used: its record kept going", id)
}

// nameClient writes the connection's client (the one ctx carries, from its initialize) and project into the session's record,
// once per connection: a person then sees the device as "Claude Code · project", not by its a-ID. A record it cannot write
// keeps its old client; the run goes on.
func (c *Connection) nameClient(ctx context.Context) {
	client, ok := ClientOf(ctx)
	if !ok || c.named.Swap(true) {
		return
	}
	if dir, err := os.Getwd(); err == nil {
		client.Project = ProjectOf(dir)
	}
	_, _ = c.Store.Update(c.Record.ID, func(r *Record) { r.Client = &client })
}

// Leave is the connection PID's end, once: a session it ran nothing in, still unused, is ended (LeaveUnused); any other is marked left,
// and a used one whose keeper is not running (the core marked it used: MarkUsed) gets one now, which ends it after its grace.
func (c *Connection) Leave(ctx context.Context, pid int) { c.left.Do(func() { c.leave(ctx, pid) }) }

func (c *Connection) leave(ctx context.Context, pid int) {
	id := c.Record.ID
	if !c.ran.Load() {
		if ended, _ := c.Store.LeaveUnused(id, pid); ended {
			return
		}
	}
	_ = c.Store.MarkLeft(id, pid)
	if again := c.Store.Read(id); again != nil && !again.Unused {
		_, _ = c.Store.StartKeeper(context.WithoutCancel(ctx), id, c.Client) // a running keeper holds the lock: nothing starts
	}
}
