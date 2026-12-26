package local_test

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"net"
	"os"
	"path/filepath"
	"strings"
	"sync"
	"testing"
	"time"

	"frostline/api/wire"
	"frostline/cli/local"
)

// madeUpKey is the key of no device.
const madeUpKey = "made-up-key-of-a-private-device-in-a-test"

// coreOf serves each connection by how, and keeps the calls it read and the input that came with each.
type coreOf struct {
	calls  []wire.Call
	inputs []string
	mu     sync.Mutex
	all    sync.WaitGroup
}

func (o *coreOf) serve(t *testing.T, how func(call *wire.Call) (accepts, answers bool)) (socket string) {
	t.Helper()
	dir, err := os.MkdirTemp("/tmp", "old") //nolint:usetesting // t.TempDir may be longer than sun_path allows
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = os.RemoveAll(dir) })
	socket = filepath.Join(dir, "core.sock")
	listener, err := listenTestSocket(t.Context(), socket)
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = listener.Close(); o.all.Wait() })
	o.all.Go(func() {
		for {
			conn, err := listener.Accept()
			if err != nil {
				return
			}
			o.all.Go(func() { o.one(conn, how) })
		}
	})
	return socket
}

func (o *coreOf) one(socket net.Conn, how func(call *wire.Call) (accepts, answers bool)) {
	defer func() { _ = socket.Close() }()
	unix, ok := socket.(*net.UnixConn)
	if !ok {
		return
	}
	conn, err := wire.NewServerConn(unix, time.Now().Add(3*time.Second))
	if err != nil {
		return
	}
	frame, _, err := conn.Recv()
	call, ok := frame.(wire.Call)
	if err != nil || !ok {
		return
	}
	accepts, answers := how(&call)
	o.mu.Lock()
	n := len(o.calls)
	o.calls, o.inputs = append(o.calls, call), append(o.inputs, "")
	o.mu.Unlock()
	if !accepts || conn.Send(wire.Accepted{Call: call.ID}) != nil || !answers {
		return
	}
	for {
		frame, _, err := conn.Recv()
		if err != nil {
			return
		}
		if in, ok := frame.(wire.Stdin); ok {
			o.mu.Lock()
			o.inputs[n] += string(in.B64)
			o.mu.Unlock()
			continue
		}
		_ = conn.Send(wire.Exit{Code: 0})
		return
	}
}

// A core from before private devices cannot read a call with a key in it, and closes the connection without a word. A shell in which
// FROSTLINE_DEVICE_KEY is set still has every command there, but none that would start an open device in place of a private one.
func TestAKeyMeetsACoreThatDoesNotKnowIt(t *testing.T) {
	t.Parallel()
	old := func(call *wire.Call) (bool, bool) { return call.DeviceKey == "", true }
	for name, tc := range map[string]struct {
		how        func(call *wire.Call) (accepts, answers bool)
		args, verb string
		key        string
		says       string // in the error
		calls      int
		tells      bool // on stderr, that it went without the key
		installs   bool // the lock of an installer is there by the time the core closes the connection
	}{
		"a command with its input":       {how: old, verb: "type", args: `{}`, key: madeUpKey, calls: 2, tells: true},
		"an ordinary start":              {how: old, verb: "up", args: `{"target":"Demo"}`, key: madeUpKey, calls: 2, tells: true},
		"a private start":                {how: old, verb: "up", args: `{"target":"Demo","private":"/k"}`, key: madeUpKey, calls: 1, says: "from before private devices"},
		"a core that knows it":           {how: func(*wire.Call) (bool, bool) { return true, true }, verb: "type", args: `{}`, key: madeUpKey, calls: 1},
		"a core that ends every call":    {how: func(*wire.Call) (bool, bool) { return false, false }, verb: "type", args: `{}`, key: madeUpKey, calls: 2, says: "call ended before exit"},
		"one that ends it with no key":   {how: func(*wire.Call) (bool, bool) { return false, false }, verb: "type", args: `{}`, calls: 1, says: "call ended before exit"},
		"one that an installer stops":    {how: func(*wire.Call) (bool, bool) { return false, false }, verb: "type", args: `{}`, key: madeUpKey, calls: 1, says: "call ended before exit", installs: true},
		"one that took it and then died": {how: func(*wire.Call) (bool, bool) { return true, false }, verb: "type", args: `{}`, key: madeUpKey, calls: 1, says: "call ended before exit"},
	} {
		t.Run(name, func(t *testing.T) {
			t.Parallel()
			ctx, cancel := context.WithTimeout(t.Context(), 10*time.Second)
			defer cancel()
			lock, core := filepath.Join(t.TempDir(), "switch"), &coreOf{}
			socket := core.serve(t, func(call *wire.Call) (accepts, answers bool) {
				if tc.installs {
					if err := os.WriteFile(lock, nil, 0o600); err != nil {
						t.Error(err)
					}
				}
				return tc.how(call)
			})
			var stderr bytes.Buffer
			_, err := (&local.Client{Socket: socket, Switch: lock}).Call(ctx, &wire.Call{V: wire.Version, ID: "test", Verb: wire.VerbName(tc.verb), Cwd: "/", Args: json.RawMessage(tc.args), Device: "mine",
				Reply: wire.ReplyText, Output: wire.OutputJSON, DeviceKey: tc.key}, nil, local.Streams{Stdin: strings.NewReader("some words"), Stderr: &stderr}, nil, nil)
			if (err != nil) != (tc.says != "") || err != nil && !strings.Contains(err.Error(), tc.says) || errors.Is(err, context.DeadlineExceeded) {
				t.Errorf("%v, want %q", err, tc.says)
			}
			core.mu.Lock()
			defer core.mu.Unlock()
			if len(core.calls) != tc.calls {
				t.Fatalf("%d calls, want %d", len(core.calls), tc.calls)
			}
			if said := stderr.String(); strings.Contains(said, "went without it") != tc.tells || strings.Contains(said, madeUpKey) {
				t.Errorf("stderr: %q", said)
			}
			last := len(core.calls) - 1
			if core.calls[last].DeviceKey != "" && tc.calls == 2 {
				t.Error("the call that went again had the key")
			}
			if err == nil && core.inputs[last] != "some words" {
				t.Errorf("the core read %q of the input", core.inputs[last])
			}
		})
	}
}
