// frostline-goru forwards typed calls from isolated JS guests to Frostline.
package main

import (
	"context"
	"encoding/binary"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net"
	"os"
	"strconv"
	"sync"
	"sync/atomic"
	"time"

	"github.com/caffeineduck/goru/executor"
	"golang.org/x/sys/unix"
)

const workerVersion = "1.1.0"

const maxRequest = 64 << 10
const maxReply = 4 << 20
const maxPending = 16

// maxLifeMS bounds a worker's whole life (its argv wall): a warm worker waits for its run, then runs at most maxRunMS.
const (
	maxLifeMS = 1_800_000
	maxRunMS  = 600_000
)

// bridgeFailureCode reports a terminal broker bridge failure to the launcher.
const bridgeFailureCode = 3

type broker struct {
	conn     net.Conn
	mu       sync.Mutex
	pending  chan struct{}
	overload atomic.Bool
	failure  atomic.Pointer[string] // first terminal bridge failure
}

// fail records the first terminal bridge failure and invalidates the stream: no
// later exchange may reuse a connection whose framing is uncertain.
func (b *broker) fail(reason string) error {
	b.failure.CompareAndSwap(nil, &reason)
	_ = b.conn.Close()
	return errors.New(*b.failure.Load())
}

func (b *broker) failed() string {
	if reason := b.failure.Load(); reason != nil {
		return *reason
	}
	return ""
}

// rejectOp receives the guest calls the lockdown refused before the bridge: an
// unknown operation or a malformed frame. Such a call ends the run.
const rejectOp = "__frostline_reject"

func rejectCall(ctx context.Context, args map[string]any) (any, error) {
	name, _ := args["fn"].(string)
	bridge, _ := ctx.Value(brokerKey{}).(*broker)
	if bridge == nil {
		return nil, errors.New("call refused")
	}
	return nil, bridge.fail("call refused before the broker: " + strconv.Quote(name[:min(len(name), 64)]))
}

func readFrame(r io.Reader, limit uint32) ([]byte, error) {
	var size uint32
	if err := binary.Read(r, binary.BigEndian, &size); err != nil {
		return nil, err
	}
	if size > limit {
		return nil, errors.New("broker frame exceeds byte limit")
	}
	body := make([]byte, size)
	_, err := io.ReadFull(r, body)
	return body, err
}

func (b *broker) forward(ctx context.Context, op string, args map[string]any) (any, error) {
	select {
	case b.pending <- struct{}{}:
		defer func() { <-b.pending }()
	default:
		b.overload.Store(true)
		return nil, errors.New("too many pending device calls")
	}

	if args == nil {
		args = map[string]any{}
	}
	type request struct {
		Op   string         `json:"op"`
		Args map[string]any `json:"args"`
	}
	body, err := json.Marshal(request{Op: op, Args: args})
	if err != nil {
		return nil, err
	}
	if len(body) > maxRequest {
		return nil, b.fail("broker request exceeds byte limit")
	}

	// Goru dispatches a batch concurrently. A Frostline broker owns one
	// device and expects exactly one request/reply exchange at a time.
	b.mu.Lock()
	defer b.mu.Unlock()
	if reason := b.failed(); reason != "" {
		return nil, errors.New(reason)
	}
	if err := ctx.Err(); err != nil {
		return nil, err
	}
	frame := binary.BigEndian.AppendUint32(make([]byte, 0, 4+len(body)), uint32(len(body)))
	if n, err := b.conn.Write(append(frame, body...)); err != nil || n != 4+len(body) {
		return nil, b.fail(fmt.Sprintf("broker bridge write failed: %v", err))
	}
	reply, err := readFrame(b.conn, maxReply)
	if err != nil {
		return nil, b.fail(fmt.Sprintf("broker bridge read failed: %v", err))
	}
	return json.RawMessage(reply), nil
}

func setLimit(kind int, size uint64) error {
	var limit unix.Rlimit
	if err := unix.Getrlimit(kind, &limit); err != nil {
		return err
	}
	limit.Max = min(limit.Max, size)
	limit.Cur = min(limit.Cur, limit.Max)
	return unix.Setrlimit(kind, &limit)
}

type limits struct {
	WallMS uint32
	CPU    uint32
	Output uint16
}

type outcome struct {
	Output string
	Error  string
	Code   int
}

func execute(ctx context.Context, engine *executor.Executor, conn net.Conn, lim limits) outcome {
	deadline, _ := ctx.Deadline()
	if err := conn.SetDeadline(deadline); err != nil {
		return outcome{Error: err.Error(), Code: 2}
	}
	body, err := readFrame(conn, 8*maxRequest)
	if err != nil {
		return outcome{Error: err.Error(), Code: 2}
	}
	var boot struct {
		Script  string
		Prelude string
		Lang    string
		// A warm worker waits for its run: the run's own wall time starts at its boot frame, and its output cap may be
		// smaller than the worker's. Neither can exceed the launch limits (the context and lim already hold those).
		WallMS uint32 `json:"wall_ms"`
		Output uint16 `json:"out_bytes"`
	}
	if err := json.Unmarshal(body, &boot); err != nil {
		return outcome{Error: err.Error(), Code: 2}
	}
	if boot.WallMS > maxRunMS {
		return outcome{Error: "invalid run limits", Code: 2}
	}
	if boot.WallMS > 0 {
		var cancel context.CancelFunc
		ctx, cancel = context.WithTimeout(ctx, time.Duration(boot.WallMS)*time.Millisecond)
		defer cancel()
		deadline, _ = ctx.Deadline()
		if err := conn.SetDeadline(deadline); err != nil {
			return outcome{Error: err.Error(), Code: 2}
		}
	}
	if boot.Output > 0 && boot.Output < lim.Output {
		lim.Output = boot.Output
	}

	if dynamicImport.MatchString(boot.Script) {
		return outcome{Error: "import is not available in a run script (write the word in pieces inside a string)", Code: 1}
	}
	bridge := &broker{conn: conn, pending: make(chan struct{}, maxPending)}
	ctx = context.WithValue(ctx, brokerKey{}, bridge)
	script, positions, err := prepareSource(ctx, boot.Script, boot.Lang)
	if err != nil {
		return outcome{Error: err.Error()[:min(len(err.Error()), int(lim.Output))], Code: 1}
	}
	result := runJS(ctx, engine, boot.Prelude+script)
	if result.Error != nil {
		result.Output = mapStack(result.Output, wrapLines(boot.Prelude), positions)
	}
	out := outcome{Output: result.Output[:min(len(result.Output), int(lim.Output)+1)]}
	switch {
	case ctx.Err() != nil:
		out.Error, out.Code = ctx.Err().Error(), 124
	case bridge.failed() != "": // set once, never cleared
		out.Error, out.Code = bridge.failed(), bridgeFailureCode
	case errors.Is(result.Error, executor.ErrProtocolViolation):
		out.Error, out.Code = "call refused before the broker: "+result.Error.Error(), bridgeFailureCode
	case errors.Is(result.Error, executor.ErrProtocolLimit):
		out.Error, out.Code = result.Error.Error(), bridgeFailureCode
	case bridge.overload.Load():
		out.Error, out.Code = "too many pending device calls", 1
	case result.Error != nil:
		out.Error, out.Code = result.Error.Error(), 1
	}
	out.Error = out.Error[:min(len(out.Error), int(lim.Output))]
	return out
}

func main() {
	if len(os.Args) == 2 && os.Args[1] == "--version" {
		fmt.Println(workerVersion)
		return
	}

	if len(os.Args) == 3 && os.Args[1] == "cache" {
		if err := fillCache(os.Args[2]); err != nil {
			fmt.Fprintln(os.Stderr, err)
			os.Exit(1)
		}
		return
	}
	if len(os.Args) < 3 || os.Args[1] != "run" {
		fmt.Fprintln(os.Stderr, "expected run and its limits")
		os.Exit(2)
	}
	result, err := runOnce(os.Args[2:])
	if err != nil {
		fmt.Fprintln(os.Stderr, err)
		os.Exit(2)
	}
	_, _ = os.Stdout.WriteString(result.Output)
	if result.Error != "" {
		fmt.Fprintln(os.Stderr, result.Error)
	}
	os.Exit(result.Code)
}
