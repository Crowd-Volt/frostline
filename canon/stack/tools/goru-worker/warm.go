package main

import (
	"context"
	"encoding/json"
	"errors"
	"io"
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

const idleTimeout = 60 * time.Second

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
			return ctx.Value(brokerKey{}).(*broker).forward(ctx, op, args)
		})
	}
	return registry
}

// serve runs the warm worker. The launcher binds the member socket and passes it
// as LISTEN_FD; the worker listens on it (so SO_PEERCRED names the worker), reads
// its 32-byte key from KEY_FD, contains itself and reports readiness on READY_FD.
func serve(args []string) error {
	if len(args) < 3 {
		return errors.New("expected listener, key and readiness descriptors")
	}
	var fds [3]int
	for i := range fds {
		fd, err := strconv.Atoi(args[i])
		if err != nil || fd < 3 {
			return errors.New("invalid worker descriptor")
		}
		fds[i] = fd
	}
	ready := os.NewFile(uintptr(fds[2]), "frostline-ready")
	defer ready.Close()
	err := startServe(fds[0], fds[1], args[3:], ready)
	if err != nil {
		io.WriteString(ready, "ERR "+err.Error())
	}
	return err
}

func startServe(listenFD, keyFD int, operations []string, ready *os.File) error {
	if err := setLimit(unix.RLIMIT_CORE, 0); err != nil {
		return err
	}
	if err := setLimit(unix.RLIMIT_DATA, 1<<30); err != nil {
		return err
	}
	keyFile := os.NewFile(uintptr(keyFD), "frostline-key")
	key, err := io.ReadAll(io.LimitReader(keyFile, authKeyBytes+1))
	keyFile.Close()
	if err != nil || len(key) != authKeyBytes {
		return errors.New("invalid worker key")
	}
	if typ, err := unix.GetsockoptInt(listenFD, unix.SOL_SOCKET, unix.SO_TYPE); err != nil || typ != unix.SOCK_SEQPACKET {
		return errors.New("the worker listener must be a Unix seqpacket socket")
	}
	closeInheritedFiles(listenFD, keyFD, int(ready.Fd()))
	if err := unix.Listen(listenFD, 8); err != nil {
		return err
	}
	if err := contain(); err != nil {
		return err
	}
	registry := brokerRegistry(operations)
	registry.Register(rejectOp, rejectCall)
	lockdown = guestLockdown(operations)
	engine, err := executor.New(registry, executor.WithEngine(executor.EngineCompiler),
		executor.WithPrecompile(javascript.New()))
	if err != nil {
		return err
	}
	defer engine.Close()

	file := os.NewFile(uintptr(listenFD), "frostline-listener")
	generic, err := net.FileListener(file)
	file.Close()
	if err != nil {
		return err
	}
	listener, ok := generic.(*net.UnixListener)
	if !ok {
		generic.Close()
		return errors.New("the worker listener must be a Unix socket")
	}
	defer listener.Close()
	if _, err := io.WriteString(ready, "OK"); err != nil {
		return err
	}
	ready.Close()

	for {
		listener.SetDeadline(time.Now().Add(idleTimeout))
		control, err := listener.AcceptUnix()
		if timeout, ok := err.(net.Error); ok && timeout.Timeout() {
			return nil
		}
		if err != nil {
			return err
		}
		if err := authenticateClient(control, key); err != nil {
			control.Close()
			continue
		}
		if serveRun(engine, control) {
			// The run ended without a clean result: retire rather than serve again.
			return nil
		}
	}
}

func recvRun(control *net.UnixConn) (limits, net.Conn, error) {
	var lim limits
	req := make([]byte, 128)
	rights := make([]byte, unix.CmsgSpace(4))
	n, oob, flags, _, err := control.ReadMsgUnix(req, rights)
	if err != nil {
		return lim, nil, err
	}
	messages, err := unix.ParseSocketControlMessage(rights[:oob])
	if err != nil {
		return lim, nil, err
	}
	var fds []int
	defer func() {
		for _, fd := range fds {
			unix.Close(fd)
		}
	}()
	for _, message := range messages {
		descriptors, err := unix.ParseUnixRights(&message)
		if err != nil {
			return lim, nil, err
		}
		fds = append(fds, descriptors...)
	}
	if len(fds) != 1 || flags&(unix.MSG_CTRUNC|unix.MSG_TRUNC) != 0 {
		return lim, nil, errors.New("invalid broker descriptor")
	}
	if err := json.Unmarshal(req[:n], &lim); err != nil {
		return lim, nil, err
	}
	if lim.WallMS == 0 || lim.WallMS > 600_000 || lim.CPU == 0 || lim.CPU > 600 || lim.Output == 0 {
		return lim, nil, errors.New("invalid run limits")
	}
	file := os.NewFile(uintptr(fds[0]), "frostline-broker")
	fds = nil
	defer file.Close()
	conn, err := net.FileConn(file)
	return lim, conn, err
}

func cpuUsed() time.Duration {
	var usage unix.Rusage
	unix.Getrusage(unix.RUSAGE_SELF, &usage)
	return time.Duration(usage.Utime.Nano() + usage.Stime.Nano())
}

// serveRun serves one authenticated run and reports whether the worker must
// retire: any run that did not end with a clean, delivered result.
func serveRun(engine *executor.Executor, control *net.UnixConn) bool {
	defer control.Close()
	if err := control.SetReadDeadline(time.Now().Add(time.Second)); err != nil {
		return true
	}
	lim, conn, err := recvRun(control)
	if err != nil {
		return true
	}
	defer conn.Close()
	control.SetReadDeadline(time.Time{})
	ctx, cancel := context.WithTimeout(context.Background(), time.Duration(lim.WallMS)*time.Millisecond)
	defer cancel()
	go func() {
		control.Read(make([]byte, 1))
		cancel()
	}()
	stop := context.AfterFunc(ctx, func() { conn.Close() })
	defer stop()

	results := make(chan outcome, 1)
	cpuStart := cpuUsed()
	go func() { results <- execute(ctx, engine, conn, lim) }()
	ticker := time.NewTicker(20 * time.Millisecond)
	defer ticker.Stop()

	var result outcome
	for {
		select {
		case <-ticker.C:
			if cpuUsed()-cpuStart >= time.Duration(lim.CPU)*time.Second {
				cancel()
				result = outcome{Error: "CPU budget exceeded", Code: 128 + int(unix.SIGXCPU)}
			} else {
				continue
			}
		case <-ctx.Done():
			result = outcome{Error: ctx.Err().Error(), Code: 124}
		case result = <-results:
			delivered := writeOutcome(control, result) == nil
			return !delivered || ctx.Err() != nil || (result.Code != 0 && result.Code != 1) || mustRetire.Load()
		}
		select {
		case <-results:
			writeOutcome(control, result)
			return true
		case <-time.After(500 * time.Millisecond):
			os.Exit(result.Code)
		}
	}
}

func writeOutcome(control *net.UnixConn, result outcome) error {
	control.SetWriteDeadline(time.Now().Add(time.Second))
	data, err := json.Marshal(result)
	if err != nil {
		return err
	}
	// Each packet fits comfortably within the kernel's Unix socket send limit.
	for len(data) > 0 {
		n := min(len(data), 8192)
		if _, err := control.Write(data[:n]); err != nil {
			return err
		}
		data = data[n:]
	}
	return nil
}

// connect relays one run. The launcher has already authenticated CONTROL_FD as
// the recorded worker; the connector contains itself before it reads anything
// from the worker and passes BROKER_FD only over that connection.
func connect(args []string) (outcome, error) {
	if len(args) != 5 {
		return outcome{}, errors.New("expected control fd, broker fd, wall ms, CPU seconds and output bytes")
	}
	controlFD, e0 := strconv.Atoi(args[0])
	fd, e1 := strconv.Atoi(args[1])
	wall, e2 := strconv.ParseUint(args[2], 10, 32)
	cpu, e3 := strconv.ParseUint(args[3], 10, 32)
	output, e4 := strconv.ParseUint(args[4], 10, 16)
	if controlFD < 3 || fd < 3 || controlFD == fd || e0 != nil || e1 != nil || e2 != nil || e3 != nil || e4 != nil {
		return outcome{}, errors.New("invalid run limits")
	}
	closeInheritedFiles(controlFD, fd, 0, 1, 2)
	if err := contain(); err != nil {
		return outcome{}, err
	}
	file := os.NewFile(uintptr(controlFD), "frostline-control")
	generic, err := net.FileConn(file)
	file.Close()
	if err != nil {
		return outcome{}, err
	}
	control, ok := generic.(*net.UnixConn)
	if !ok {
		generic.Close()
		return outcome{}, errors.New("the control descriptor must be a Unix socket")
	}
	defer control.Close()
	if typ, err := unix.GetsockoptInt(controlFD, unix.SOL_SOCKET, unix.SO_TYPE); err == nil && typ != unix.SOCK_SEQPACKET {
		return outcome{}, errors.New("the control descriptor must be a seqpacket socket")
	}
	control.SetDeadline(time.Now().Add(time.Duration(wall)*time.Millisecond + time.Second))
	request, err := json.Marshal(limits{WallMS: uint32(wall), CPU: uint32(cpu), Output: uint16(output)})
	if err != nil {
		return outcome{}, err
	}
	_, _, err = control.WriteMsgUnix(request, unix.UnixRights(fd), nil)
	unix.Close(fd)
	if err != nil {
		return outcome{}, err
	}
	// JSON can expand output by six bytes per input byte. Connection close
	// terminates the response and signals any client disappearance to serveRun.
	var data []byte
	var packet [8192]byte
	for {
		n, err := control.Read(packet[:])
		if errors.Is(err, io.EOF) || (err == nil && n == 0) {
			break
		}
		if err != nil {
			return outcome{}, err
		}
		if len(data)+n > 12*(int(output)+1)+1024 {
			return outcome{}, errors.New("worker result exceeds byte limit")
		}
		data = append(data, packet[:n]...)
	}
	var result outcome
	if err := json.Unmarshal(data, &result); err != nil {
		return outcome{}, err
	}
	return result, nil
}
