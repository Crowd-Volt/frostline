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
	"strings"
	"sync"
	"sync/atomic"
	"time"

	"github.com/caffeineduck/goru/executor"
	"golang.org/x/sys/unix"
)

const workerVersion = "1.2.0"

// protocol is the Code Mode frame protocol (warmFrame, bootFrame). The worker ships in the kit and the host in the CLI, which
// can be different releases: the host names its protocol in the first frame, and a worker of another refuses the run plainly.
// The CLI's constant (canon/go/codemode/run worker_linux.go) is held equal by its TestTheCLIAndTheWorkerSpeakOneProtocol.
const protocol = 2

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

// A worker reads two frames. The first, once it is contained, is the prelude: the worker evaluates it while it waits for its run,
// so a warm worker has QuickJS started and the prelude parsed before the run is known. The prelude ends by asking for its run
// (bootOp): the worker then reads the boot frame, the run itself, and answers the guest with the script, which the prelude
// evaluates in its own scope with the one eval the lockdown hands out (lockdown.go).
type warmFrame struct {
	Prelude  string `json:"prelude"`
	Protocol int    `json:"protocol"`
}

type bootFrame struct {
	Script string
	Lang   string
	// OriginMS is the run's start in Unix milliseconds, the origin of the script's clock.
	OriginMS int64 `json:"origin_ms"`
	// A warm worker waits for its run: the run's own wall time starts at its boot frame, and its output cap may be smaller than
	// the worker's. Neither can exceed the launch limits (the context and lim already hold those).
	WallMS uint32 `json:"wall_ms"`
	Output uint16 `json:"out_bytes"`
}

// bootOp is the guest's one call for its run. Only the lockdown's boot sends it. The frame check refuses it from an intact realm,
// but a script can subvert the check; the authority is bootCall's compare-and-swap (one answer) and the started gate (no broker
// call before that answer).
const bootOp = "__frostline_boot"

type bootKey struct{}

// pending is the run a warm worker waits for: the boot call fills it.
type pending struct {
	conn      net.Conn
	stop      context.CancelCauseFunc // ends the run at its wall time
	lim       *limits
	timer     *time.Timer
	ended     *outcome // a boot that ended the run before its script ran
	positions [][]position
	mu        sync.Mutex  // guards what the boot call learns; never held while it waits for the boot frame
	booted    atomic.Bool // the prelude asked for its run
	started   atomic.Bool // the boot call answered with the run: broker calls are allowed from here on
}

// end records the outcome of a boot that ends the run, and returns the error the guest's boot call throws.
func (p *pending) end(out outcome) error {
	p.mu.Lock()
	defer p.mu.Unlock()
	p.ended = &out
	return errors.New(out.Error)
}

// bootCall reads the run's boot frame and answers the guest with its script and start. It answers once: a second call ends the
// run.
func bootCall(ctx context.Context, _ map[string]any) (any, error) {
	run, _ := ctx.Value(bootKey{}).(*pending)
	bridge, _ := ctx.Value(brokerKey{}).(*broker)
	if run == nil || bridge == nil {
		return nil, errors.New("call refused")
	}
	if !run.booted.CompareAndSwap(false, true) {
		return nil, bridge.fail("call refused before the broker: the run already started")
	}
	if failed := bridge.failed(); failed != "" { // a refused call before the boot ended the run and closed the stream
		return nil, errors.New(failed)
	}
	bridge.mu.Lock()
	body, err := readFrame(run.conn, 8*maxRequest)
	bridge.mu.Unlock()
	if err != nil {
		return nil, run.end(outcome{Error: err.Error(), Code: 2})
	}
	var boot bootFrame
	if err := json.Unmarshal(body, &boot); err != nil {
		return nil, run.end(outcome{Error: err.Error(), Code: 2})
	}
	if boot.WallMS > maxRunMS {
		return nil, run.end(outcome{Error: "invalid run limits", Code: 2})
	}
	if boot.WallMS > 0 {
		wall := time.Duration(boot.WallMS) * time.Millisecond
		run.mu.Lock()
		run.timer = time.AfterFunc(wall, func() { run.stop(context.DeadlineExceeded) })
		run.mu.Unlock()
		if deadline, ok := ctx.Deadline(); !ok || time.Now().Add(wall).Before(deadline) {
			if err := run.conn.SetDeadline(time.Now().Add(wall)); err != nil {
				return nil, run.end(outcome{Error: err.Error(), Code: 2})
			}
		}
	}
	run.mu.Lock()
	if boot.Output > 0 && boot.Output < run.lim.Output {
		run.lim.Output = boot.Output
	}
	output := int(run.lim.Output)
	run.mu.Unlock()
	if dynamicImport.MatchString(boot.Script) {
		return nil, run.end(outcome{Error: "import is not available in a run script (write the word in pieces inside a string)", Code: 1})
	}
	script, positions, err := prepareSource(ctx, boot.Script, boot.Lang)
	if err != nil {
		return nil, run.end(outcome{Error: err.Error()[:min(len(err.Error()), output)], Code: 1})
	}
	run.mu.Lock()
	run.positions = positions
	run.mu.Unlock()
	run.started.Store(true)
	return map[string]any{"script": script, "origin_ms": boot.OriginMS}, nil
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
	var warm warmFrame
	if err := json.Unmarshal(body, &warm); err != nil {
		return outcome{Error: err.Error(), Code: 2}
	}
	if warm.Protocol != protocol {
		return outcome{Error: fmt.Sprintf("this kit's Code Mode worker speaks protocol %d and the CLI %d: install the kit and the CLI of one release", protocol, warm.Protocol), Code: 2}
	}
	ctx, stop := context.WithCancelCause(ctx)
	defer stop(nil)
	run := &pending{conn: conn, stop: stop, lim: &lim}
	bridge := &broker{conn: conn, pending: make(chan struct{}, maxPending)}
	ctx = context.WithValue(context.WithValue(ctx, brokerKey{}, bridge), bootKey{}, run)
	result := runJS(ctx, engine, warm.Prelude)
	run.mu.Lock()
	defer run.mu.Unlock()
	if run.timer != nil {
		run.timer.Stop()
	}
	switch {
	case run.ended != nil:
		return *run.ended
	case !run.booted.Load() && ctx.Err() == nil:
		return outcome{Error: "the prelude did not ask for its run", Code: 2}
	}
	if result.Error != nil {
		result.Output = mapStack(result.Output, bootLine(warm.Prelude), run.positions)
	}
	out := outcome{Output: result.Output[:min(len(result.Output), int(lim.Output)+1)]}
	switch {
	case ctx.Err() != nil:
		out.Error, out.Code = context.Cause(ctx).Error(), 124
	case bridge.failed() != "": // set once, never cleared
		out.Error, out.Code = bridge.failed(), bridgeFailureCode
	case errors.Is(result.Error, executor.ErrProtocolViolation):
		out.Error, out.Code = "call refused before the broker: "+result.Error.Error(), bridgeFailureCode
	case errors.Is(result.Error, executor.ErrProtocolLimit):
		out.Error, out.Code = result.Error.Error(), bridgeFailureCode
	case bridge.overload.Load():
		out.Error, out.Code = "too many pending device calls", 1
	case result.Error != nil && strings.Contains(result.Error.Error(), "wasm error: out of bounds memory access"):
		// QuickJS in wasm has no stack check, and this build lays its data out before its 64 KB stack: recursion past the stack
		// (about 200 nested calls) first overwrites the interpreter's static memory, and the run ends only when that trips a
		// trap, which may come later or as another trap. The wasm and WASI boundary, the host's decoder and the
		// one run per worker hold either way. Only an out-of-bounds trap is labelled, and only as a likely cause.
		out.Error, out.Code = "RangeError: the script overran the interpreter (likely recursion deeper than about 200 calls): "+result.Error.Error(), 1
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
