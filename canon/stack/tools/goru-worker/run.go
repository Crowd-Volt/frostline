package main

import (
	"context"
	"errors"
	"fmt"
	"net"
	"os"
	"regexp"
	"strconv"
	"time"

	"github.com/caffeineduck/goru/executor"
	"github.com/caffeineduck/goru/hostfunc"
	"github.com/caffeineduck/goru/language/javascript"
	"golang.org/x/sys/unix"
)

type brokerKey struct{}

// lockdown is the guest capability lockdown for this worker's operations.
var lockdown string

// dynamicImport finds the one syntax that could reach QuickJS's native modules
// after the lockdown removed the code-from-string constructors.
var dynamicImport = regexp.MustCompile(`\bimport\b`)

func runJS(ctx context.Context, engine *executor.Executor, code string) executor.Result {
	// The host decoder is authoritative (goru re-review finding 6): a malformed or
	// unknown call ends the run before it is queued, whatever the guest does.
	return engine.Run(ctx, javascript.New(), lockdown+code, executor.WithTimeout(0), executor.WithStrictProtocol())
}

func brokerRegistry(operations []string) *hostfunc.Registry {
	registry := hostfunc.NewRegistry()
	for _, op := range operations {
		registry.Register(op, func(ctx context.Context, args map[string]any) (any, error) {
			bridge := ctx.Value(brokerKey{}).(*broker) //nolint:forcetypeassert // execute() puts the broker in the context of every run before the engine starts
			// A call before the boot's answer would read the boot frame as its reply: the prelude makes none, and one ends the run.
			if run, _ := ctx.Value(bootKey{}).(*pending); run == nil || !run.started.Load() {
				return nil, bridge.fail("call refused before the broker: " + strconv.Quote(op) + " before the run started")
			}
			return bridge.forward(ctx, op, args)
		})
	}
	return registry
}

// runOnce contains a disposable worker before it reads its first frame.
func runOnce(args []string) (outcome, error) {
	// Nothing the launcher or a caller left open survives: only stdin (the broker
	// socket), stdout, stderr and the runtime's own poller. First, and fatal.
	if err := closeInherited(); err != nil {
		return outcome{}, fmt.Errorf("containment: close inherited descriptors: %w", err)
	}
	if len(args) < 3 {
		return outcome{}, errors.New("expected wall milliseconds, CPU seconds and output bytes")
	}
	wall, e1 := strconv.ParseUint(args[0], 10, 32)
	cpu, e2 := strconv.ParseUint(args[1], 10, 32)
	output, e3 := strconv.ParseUint(args[2], 10, 16)
	if e1 != nil || e2 != nil || e3 != nil || wall == 0 || wall > maxLifeMS || cpu == 0 || cpu > 600 || output == 0 {
		return outcome{}, errors.New("invalid run limits")
	}
	if err := setLimit(unix.RLIMIT_CORE, 0); err != nil {
		return outcome{}, err
	}
	if err := setLimit(unix.RLIMIT_DATA, 1<<30); err != nil {
		return outcome{}, err
	}
	if err := setLimit(unix.RLIMIT_CPU, cpu); err != nil {
		return outcome{}, err
	}
	if err := setLimit(unix.RLIMIT_NOFILE, maxOpenFiles); err != nil {
		return outcome{}, err
	}
	conn, err := net.FileConn(os.Stdin)
	_ = os.Stdin.Close()
	if err != nil {
		return outcome{}, err
	}
	defer func() { _ = conn.Close() }()
	if _, ok := conn.(*net.UnixConn); !ok {
		return outcome{}, errors.New("the broker descriptor must be a Unix socket")
	}
	operations := args[3:]
	registry := brokerRegistry(operations)
	registry.Register(rejectOp, rejectCall)
	registry.Register(bootOp, bootCall)
	lockdown = guestLockdown(operations)
	// QuickJS is compiled, or loaded from the installer's cache (cache.go), before containment: no input has been read
	// yet, and a contained worker opens no file.
	engine, err := newEngine(registry, readOnlyCache())
	if err != nil {
		return outcome{}, err
	}
	defer func() { _ = engine.Close() }()
	if err := contain(); err != nil {
		return outcome{}, err
	}
	ctx, cancel := context.WithTimeout(context.Background(), time.Duration(wall)*time.Millisecond)
	defer cancel()
	return execute(ctx, engine, conn, limits{WallMS: uint32(wall), CPU: uint32(cpu), Output: uint16(output)}), nil
}
