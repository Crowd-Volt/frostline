//go:build linux

package main

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"net"
	"os"
	"regexp"
	"sync"
	"syscall"
	"time"

	"frostline/adapters/ctrl"
	"frostline/adapters/hostfacts"
	"frostline/api/local"
	"frostline/api/wire"
	"frostline/internal/strictjson"
)

const (
	brokerConcurrency = 16
	brokerAdmission   = 2 * time.Second
	brokerOperation   = 10 * time.Second
	brokerWrite       = time.Second
	brokerArgsMax     = 1024
	brokerResultMax   = wire.MaxFrame - 1024
	brokerRetryFirst  = 5 * time.Millisecond
	brokerRetryMax    = time.Second
)

var (
	errBrokerConfig = errors.New("device broker requires a distinct core UID, device UID, and trusted resolver")
	brokerDevice    = regexp.MustCompile(`^[A-Za-z0-9][A-Za-z0-9-]{0,15}$`) // frostline_users.DEVICE_RE
	brokerSession   = regexp.MustCompile(`^[A-Za-z0-9][A-Za-z0-9._-]{0,191}$`)
	brokerEpoch     = regexp.MustCompile(`^[0-9a-f]{32}$`)
)

// DeviceBrokerResolver returns a resident endpoint from trusted host launch data.
// The device and session are lookup keys. The request never supplies endpoint paths or PIDs.
type DeviceBrokerResolver func(context.Context, wire.DeviceID, ctrl.SessionKey) (hostfacts.ControlEndpoint, error)

type deviceBroker struct {
	resolve   DeviceBrokerResolver
	coreUID   uint32
	deviceUID uint32
}

// ServeDeviceBroker serves the typed device protocol on an already prepared host listener.
// The epoch activation slice supplies the inherited listener and trusted resolver.
func ServeDeviceBroker(
	ctx context.Context, listener *net.UnixListener, coreUID, deviceUID uint32, resolve DeviceBrokerResolver,
) error {
	if !brokerCredentialsMatch(os.Getuid(), os.Geteuid(), coreUID, deviceUID) ||
		resolve == nil || listener == nil {
		return errBrokerConfig
	}
	if err := local.PassSenders(listener); err != nil {
		return fmt.Errorf("prepare device broker listener: %w", err)
	}
	broker := deviceBroker{coreUID: coreUID, deviceUID: deviceUID, resolve: resolve}
	return broker.serve(ctx, listener)
}

func brokerCredentialsMatch(uid, effectiveUID int, coreUID, deviceUID uint32) bool {
	return uid > 0 && uid == effectiveUID && uint64(uid) == uint64(deviceUID) && coreUID != 0 && coreUID != deviceUID
}

type brokerAcceptor interface {
	AcceptUnix() (*net.UnixConn, error)
	Close() error
}

func (b deviceBroker) serve(ctx context.Context, listener brokerAcceptor) error {
	stop := context.AfterFunc(ctx, func() { _ = listener.Close() })
	defer stop()
	slots := make(chan struct{}, brokerConcurrency)
	var workers sync.WaitGroup
	defer workers.Wait()
	var retry time.Duration
	for {
		select {
		case slots <- struct{}{}:
		case <-ctx.Done():
			return ctx.Err()
		}
		conn, err := listener.AcceptUnix()
		if err != nil {
			<-slots
			if ctx.Err() != nil {
				return ctx.Err()
			}
			if !retryBrokerAccept(err) {
				return fmt.Errorf("accept device broker connection: %w", err)
			}
			retry = min(max(brokerRetryFirst, 2*retry), brokerRetryMax)
			timer := time.NewTimer(retry)
			select {
			case <-timer.C:
			case <-ctx.Done():
				timer.Stop()
				return ctx.Err()
			}
			continue
		}
		retry = 0
		workers.Go(func() {
			defer func() { <-slots }()
			b.serveConn(ctx, conn)
		})
	}
}

func retryBrokerAccept(err error) bool {
	return errors.Is(err, syscall.EMFILE) || errors.Is(err, syscall.ENFILE) ||
		errors.Is(err, syscall.ENOBUFS) || errors.Is(err, syscall.ENOMEM) || errors.Is(err, syscall.ECONNABORTED)
}

func (b deviceBroker) serveConn(ctx context.Context, conn *net.UnixConn) {
	defer conn.Close() //nolint:errcheck // one request per connection
	stop := context.AfterFunc(ctx, func() { _ = conn.Close() })
	defer stop()
	uid, err := local.PeerUID(conn)
	if err != nil || uid != b.coreUID {
		return
	}
	stream, err := wire.NewServerConn(conn, time.Now().Add(brokerAdmission))
	if err != nil {
		return
	}
	defer stream.Close() //nolint:errcheck // release the kernel sender pidfd
	frame, files, err := stream.Recv()
	if err != nil {
		return
	}
	for _, file := range files {
		_ = file.Close()
	}
	call, ok := frame.(wire.Call)
	if !ok {
		return
	}
	reply := b.reply(ctx, stream.Sender(), &call)
	if stream.SetWriteDeadline(time.Now().Add(brokerWrite)) != nil {
		return
	}
	_ = stream.Send(reply)
}

type brokerArgs struct {
	Session    ctrl.SessionKey `json:"session"`
	Epoch      ctrl.Epoch      `json:"epoch"`
	Generation ctrl.Generation `json:"generation"`
	After      uint64          `json:"after"`
	TimeoutMS  uint16          `json:"timeout_ms"`
	AllNodes   bool            `json:"all_nodes"`
	Hit        bool            `json:"hit"`
}

func decodeBrokerCall(call *wire.Call) (brokerArgs, bool) {
	if !brokerDevice.MatchString(string(call.Device)) || len(call.Args) > brokerArgsMax || len(call.FDs) != 0 ||
		len(call.Env) != 0 || len(call.FlowEnv) != 0 || len(call.LaunchSecrets) != 0 || call.Cwd != "/" || call.Origin != "" ||
		call.DeadlineMS != 0 || call.RunOwnerOnly || call.TTY != (wire.TTY{}) ||
		call.Reply != wire.ReplyTyped || call.Output != wire.OutputJSON {
		return brokerArgs{}, false
	}
	fields := []string{"session"}
	fenced := false
	switch call.Verb {
	case "device-ping":
	case "device-tree":
		fields = append(fields, "epoch", "generation", "all_nodes", "hit")
		fenced = true
	case "device-present-wait":
		fields = append(fields, "epoch", "generation", "after", "timeout_ms")
		fenced = true
	default:
		return brokerArgs{}, false
	}
	var raw map[string]json.RawMessage
	if strictjson.Validate(call.Args) != nil || json.Unmarshal(call.Args, &raw) != nil || len(raw) != len(fields) {
		return brokerArgs{}, false
	}
	for _, field := range fields {
		if value := raw[field]; len(value) == 0 || string(value) == "null" {
			return brokerArgs{}, false
		}
	}
	var args brokerArgs
	if json.Unmarshal(call.Args, &args) != nil || !brokerSession.MatchString(string(args.Session)) {
		return brokerArgs{}, false
	}
	if fenced && (args.Generation == 0 || !brokerEpoch.MatchString(string(args.Epoch))) {
		return brokerArgs{}, false
	}
	if call.Verb == "device-present-wait" && (args.TimeoutMS < 1 || args.TimeoutMS > 1000) {
		return brokerArgs{}, false
	}
	return args, true
}

func brokerFailure(code wire.Code, message string) wire.Exit {
	return wire.Exit{Code: 1, Error: &wire.Error{Code: code, Message: message, Effect: wire.EffectNone}}
}

func (b deviceBroker) reply(ctx context.Context, sender *wire.Sender, call *wire.Call) wire.Exit {
	if sender == nil || sender.UID != b.coreUID {
		return brokerFailure(wire.CodeDenied, "device broker requires the core UID")
	}
	args, ok := decodeBrokerCall(call)
	if !ok {
		return brokerFailure(wire.CodeUsage, "invalid typed device request")
	}
	ctx, cancel := context.WithTimeout(ctx, brokerOperation)
	defer cancel()
	endpoint, err := b.resolve(ctx, call.Device, args.Session)
	if err != nil || endpoint.Key != args.Session || endpoint.UID != b.deviceUID {
		return brokerFailure(wire.CodeStaleSession, "device session is unavailable")
	}
	client := ctrl.Client{Dial: endpoint.Dial}
	result, err := brokerDispatch(ctx, client, call.Verb, args)
	switch {
	case errors.Is(ctx.Err(), context.DeadlineExceeded):
		return brokerFailure(wire.CodeDeadline, "device operation timed out")
	case errors.Is(err, ctrl.ErrStale):
		return brokerFailure(wire.CodeStaleSession, "device session changed")
	case err != nil || len(result) > brokerResultMax:
		return brokerFailure(wire.CodeDeviceFailure, "device reply is unavailable")
	default:
		return wire.Exit{Result: result}
	}
}

func brokerDispatch(ctx context.Context, client ctrl.Client, verb wire.VerbName, args brokerArgs) (json.RawMessage, error) {
	expected := ctrl.Identity{
		Session: args.Session, Epoch: args.Epoch, Generation: args.Generation, Version: 2,
	}
	switch verb {
	case "device-ping":
		identity, err := client.Ping(ctx)
		if err != nil {
			return nil, err
		}
		if identity.Session != args.Session {
			return nil, ctrl.ErrStale
		}
		return json.Marshal(identity)
	case "device-tree":
		return client.Tree(ctx, expected, args.AllNodes, args.Hit)
	case "device-present-wait":
		count, err := client.PresentWait(ctx, expected, args.After, args.TimeoutMS)
		if err != nil {
			return nil, err
		}
		return json.Marshal(struct {
			Count *uint64 `json:"count"`
		}{Count: count})
	default:
		return nil, ctrl.ErrProtocol
	}
}
