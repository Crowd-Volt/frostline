package devicehub

import (
	"bytes"
	"context"
	"crypto/rand"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"io/fs"
	"net"
	"os"
	"os/signal"
	"runtime"
	"strconv"
	"strings"
	"syscall"
	"time"

	"frostline/api/wire"
	"frostline/cli/agentdevice"
	"frostline/cli/local"
	"frostline/schema"
)

// Command is the hidden command word; it becomes `device-hub` in the change that documents it.
const Command = "_device-hub"

// DefaultPort is the port the hub listens on unless --port names another: a fixed one, so the URL saved in T3 Code
// outlives a restart. On a box others log in to, the hub refuses it unless --port names it (Options.Shared).
const DefaultPort = 17380

// listTimeout bounds one `device list`: a core or serve that stops answering fails the routes instead of holding them.
const listTimeout = 10 * time.Second

// Options is one hub.
type Options struct {
	Send      agentdevice.Send // the front's call path
	Admit     agentdevice.Admitter
	Stderr    io.Writer
	Origin    wire.Origin
	Device    string // --device: serve only this device
	ConfigDir string // the token's folder: $XDG_CONFIG_HOME/frostline/device-hub
	// Shared says why other people may have accounts on this box (SharedBox); "" when it is one account's. There another
	// account could listen on the fixed port while this hub is down and catch the token and what is typed, so the hub
	// starts only on a port --port names.
	Shared    string
	Port      int
	PortGiven bool // --port was given
	NewToken  bool
	Trace     bool
}

// ParseArgs reads the words after the command: [--port N] [--new-token] [--trace]. problem is a usage refusal.
func ParseArgs(args []string) (o Options, problem string) {
	o.Port = DefaultPort
	for i := 0; i < len(args); i++ {
		arg := args[i]
		value, inline := "", false
		if name, v, ok := strings.Cut(arg, "="); ok && name == "--port" {
			arg, value, inline = name, v, true
		}
		switch arg {
		case "--port":
			if !inline {
				if i+1 >= len(args) {
					return o, "--port takes a number from 0 (the kernel picks) to 65535"
				}
				i++
				value = args[i]
			}
			port, err := strconv.Atoi(value)
			if err != nil || port < 0 || port > 65535 {
				return o, "--port takes a number from 0 (the kernel picks) to 65535"
			}
			o.Port, o.PortGiven = port, true
		case "--new-token":
			o.NewToken = true
		case "--trace":
			o.Trace = true
		default:
			return o, "unknown argument " + arg + ": frostline " + Command + " [--port N] [--new-token] [--trace]"
		}
	}
	return o, ""
}

// Run serves the hub until ctx ends, SIGINT or SIGTERM, or the box stops accepting this caller, and returns the exit code.
func Run(ctx context.Context, o *Options) int {
	say := func(format string, args ...any) {
		_, _ = fmt.Fprintf(o.Stderr, "frostline device-hub: "+format+"\n", args...)
	}
	if o.Shared != "" && !o.PortGiven {
		say("%s: another account could listen on 127.0.0.1:%d while your hub is down and catch your token and what you "+
			"type; choose a port with --port N and give T3 Code that URL", o.Shared, DefaultPort)
		return 2
	}
	if runtime.GOOS != "linux" {
		say("on this system only the token guards the hub: no check of the connecting account runs, and a token on a " +
			"client's command line is not caught")
	}
	token, tokenPath, err := loadToken(o.ConfigDir, o.NewToken)
	if err != nil {
		say("%v", err)
		return 1
	}
	ctx, stop := signal.NotifyContext(ctx, os.Interrupt, syscall.SIGTERM)
	defer stop()
	ctx, cancel := context.WithCancelCause(ctx)
	defer cancel(nil)
	listener, err := (&net.ListenConfig{}).Listen(ctx, "tcp4", "127.0.0.1:"+strconv.Itoa(o.Port))
	if err != nil {
		say("listen on 127.0.0.1:%d: %v", o.Port, err)
		return 1
	}
	addr, ok := listener.Addr().(*net.TCPAddr)
	if !ok {
		_ = listener.Close()
		say("listen on 127.0.0.1: no TCP address")
		return 1
	}
	host := addr.String() // 127.0.0.1:PORT: the Host the hub takes and the address it says it serves
	fatal := func(cause error) { say("%v", cause); cancel(cause) }
	log := agentdevice.NewRefusalLog(say)
	refused := func(err error) {
		if errors.Is(err, agentdevice.ErrSecretLeaked) {
			// The leaked token must not outlive this hub: without its file, the next start makes a new one.
			if rmErr := os.Remove(tokenPath); rmErr != nil && !errors.Is(rmErr, fs.ErrNotExist) {
				fatal(fmt.Errorf("a client passed the hub's token on its command line, where any account can read it, "+
					"and its file could not be removed (%w); start the hub again with --new-token and give T3 Code the new one", rmErr))
				return
			}
			fatal(errors.New("a client passed the hub's token on its command line, where any account can read it; its file " +
				"is removed: start the hub again and give T3 Code the new token"))
			return
		}
		log.Refused(time.Now(), err)
	}
	trace := func(string, ...any) {}
	if o.Trace {
		trace = say
	}
	call := frontCall(o, fatal)
	srv := newServer(call, liveCall(o, fatal), o.Device, token, host, trace)
	srv.admit = func(c net.Conn) error { return o.Admit(c, token) }
	srv.refused = refused
	httpServer := srv.httpServer()
	served := make(chan error, 1)
	go func() { served <- httpServer.Serve(agentdevice.AdmitListener(listener, o.Admit, token, refused)) }()
	say("serving http://%s for T3 Code's Device panel; its token is in %s", host, tokenPath)
	code := 0
	select {
	case <-ctx.Done():
		if cause := context.Cause(ctx); cause != nil && !errors.Is(cause, context.Canceled) {
			code = 1
		}
	case err := <-served:
		say("%v", err)
		code = 1
	}
	srv.live.stopAll()
	shutdown, done := context.WithTimeout(context.WithoutCancel(ctx), 2*time.Second)
	defer done()
	_ = httpServer.Shutdown(shutdown)
	return code
}

func newServer(call verbCall, start liveStart, only, token, host string, trace func(string, ...any)) *server {
	read := func(ctx context.Context) ([]byte, error) {
		out, code, err := call(ctx, "", "device list", map[string]any{})
		if err == nil && code != 0 {
			err = verbFailure(out)
		}
		return out, err
	}
	return &server{call: call, devices: &deviceList{read: read, now: time.Now, only: only, timeout: listTimeout}, live: newSessions(start, trace),
		token: token, host: host, trace: trace, now: time.Now, holdIdle: holdIdle, holdRenew: holdRenew, admit: func(net.Conn) error { return nil }, refused: func(error) {}}
}

// frontCall runs one verb through the front's call path, as agent-device does (agentdevice.FrontCore); an error after
// which the box no longer accepts this caller ends the hub.
func frontCall(o *Options, fatal func(error)) verbCall {
	return func(ctx context.Context, device, verb string, args any) ([]byte, int, error) {
		raw, err := json.Marshal(args)
		if err != nil {
			return nil, 0, err
		}
		core := &agentdevice.FrontCore{Send: o.Send, Device: wire.DeviceID(device), Origin: o.Origin}
		reply, err := core.Call(ctx, verb, raw, nil)
		if errors.Is(err, agentdevice.ErrFatal) {
			fatal(err)
		}
		return reply.JSON, reply.Code, err
	}
}

// liveCall starts `live` on a device through the front's call path, with the session's pipes as its streams.
func liveCall(o *Options, fatal func(error)) liveStart {
	return func(ctx context.Context, name string, stdin io.Reader, stdout io.Writer) error {
		args := json.RawMessage(`{}`)
		if _, err := schema.DecodeArgs("live", args); err != nil {
			return err
		}
		call := &wire.Call{V: wire.Version, ID: wire.CallID(rand.Text()), Verb: "live", Args: args, Device: wire.DeviceID(name),
			Reply: wire.ReplyText, Output: wire.OutputJSON, Cwd: "/", Origin: o.Origin}
		var stderr bytes.Buffer
		noFiles := func(context.Context, wire.Artifact, *os.File) error {
			return errors.New("the hub takes no artifact files")
		}
		exit, err := o.Send(ctx, call, local.Streams{Stdin: stdin, Stdout: stdout, Stderr: &limitedBuffer{b: &stderr, n: 4096}}, noFiles)
		if err != nil {
			if fatalErr := agentdevice.Classify(err); errors.Is(fatalErr, agentdevice.ErrFatal) {
				fatal(fatalErr)
			}
			return err
		}
		if exit.Code != 0 {
			return fmt.Errorf("live exited %d: %s", exit.Code, strings.TrimSpace(stderr.String()))
		}
		return nil
	}
}

// limitedBuffer keeps the first n bytes written to it and drops the rest.
type limitedBuffer struct {
	b *bytes.Buffer
	n int
}

func (l *limitedBuffer) Write(p []byte) (int, error) {
	if room := l.n - l.b.Len(); room > 0 {
		l.b.Write(p[:min(room, len(p))])
	}
	return len(p), nil
}
