//go:build linux

package run

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"io"
	"os"
	"os/exec"
	"slices"
	"strconv"
	"strings"
	"sync"
	"testing"
	"time"

	"frostline/codemode"
	"frostline/codemode/runjson"
)

// The guest bridge runs a Code Mode script the way the goru worker does, against a real Broker and a fake device
// (stack/tools/tests/codemode_bridge.py, ported). The guest is node running the real prelude (codemode.Surface.Prelude) and
// guest body (codemode.GuestBody): the same JavaScript the QuickJS worker runs. Its `call` is synchronous and speaks the
// worker's own frames (a 4-byte big-endian length, then the JSON envelope {op, args}) over two pipes, and every frame is
// answered by Broker.Handle as Pump answers it: a frame past its byte limit or not JSON ends the exchange, and a broker
// hangup closes the guest's end after its reply. So a script exercises the prelude, the broker's failure rules and the
// reducers together. It does not cover the QuickJS engine itself or the sandbox; the worker's own tests do.

// guestShim is node's half of the bridge: `call` writes one request frame and blocks on its reply frame. The worker's WASI
// clock reads one fixed instant (MEASURED 11-24 bench: 1 ms across a 91 s run); node's would advance, so it is pinned too.
const guestShim = `
const fs = require("fs");
const IN = Number(process.env.BRIDGE_IN), OUT = Number(process.env.BRIDGE_OUT);
const readExactly = size => {
    const buffer = Buffer.alloc(size);
    for (let got = 0; got < size;) {
        const n = fs.readSync(IN, buffer, got, size - got, null);
        if (n === 0) throw new Error("broker bridge read failed: EOF");
        got += n;
    }
    return buffer;
};
Date.now = () => 1700000000000;
globalThis.call = (op, args) => {
    const body = Buffer.from(JSON.stringify({op, args: args === undefined ? {} : args}), "utf8");
    const head = Buffer.alloc(4);
    head.writeUInt32BE(body.length);
    fs.writeSync(OUT, Buffer.concat([head, body]));
    return JSON.parse(readExactly(readExactly(4).readUInt32BE(0)).toString("utf8"));
};
`

// guestRun is one script's run: node's exit status, its stdout and stderr together, the broker that answered it, and how
// the frame exchange ended.
type guestRun struct {
	started time.Time
	broker  *Broker
	out     string
	pumped  Pumped
	status  int
	adopted bool // the broker adopted the uncaught error as run_script does (failuresFinish)
}

// guestOptions shape one guest run; the zero value is the Python bridge's default broker (run r-bridge on device d1).
type guestOptions struct {
	broker    *Broker        // an existing broker; nil makes one from opts
	opts      *BrokerOptions // the broker's options; Caller, RunID and Device are filled in when unset
	prelude   string         // JavaScript run before the prelude, after the shim (a test's own globals)
	timeout   time.Duration  // node's wall limit, 30 s when zero
	startedMS int64          // the prelude's clock origin; the run's start when zero
}

// nodeOrSkip is node's path, or skips the test when node is not on PATH (the Python bridge's skipUnless(NODE)).
func nodeOrSkip(t *testing.T) string {
	t.Helper()
	node, err := exec.LookPath("node")
	if err != nil {
		t.Skip("node runs the guest prelude here")
	}
	return node
}

// guestBroker is the broker a guest run gets by default: the Python bridge's Broker(cli, run_id="r-bridge", device="d1",
// journal=False).
func guestBroker(t *testing.T, caller Caller, opts *BrokerOptions) *Broker {
	t.Helper()
	o := BrokerOptions{}
	if opts != nil {
		o = *opts
	}
	if o.Caller == nil {
		o.Caller = caller
	}
	if o.RunID == "" {
		o.RunID = "r-bridge"
	}
	if o.Device == "" {
		o.Device = "d1"
	}
	if o.State == "" {
		o.State = t.TempDir()
	}
	b, err := NewBroker(&o)
	if err != nil {
		t.Fatalf("NewBroker: %v", err)
	}
	return b
}

// guestBoot is the worker's boot in node: __flBoot answers the run's script (the guest body) and start once, as the lockdown does,
// and the prelude's last line evaluates the script in the prelude's scope.
func guestBoot(script string, originMS int64) string {
	text, _ := json.Marshal(codemode.GuestBody(script))
	return "globalThis.__flBoot = () => { delete globalThis.__flBoot; return {script: " + string(text) + ", origin_ms: " +
		strconv.FormatInt(originMS, 10) + "}; };\n"
}

// runGuest runs script as the body of an async function in node, every call answered by the broker.
func runGuest(t *testing.T, script string, caller Caller, options *guestOptions) *guestRun {
	t.Helper()
	node := nodeOrSkip(t)
	if options == nil {
		options = &guestOptions{}
	}
	b := options.broker
	if b == nil {
		b = guestBroker(t, caller, options.opts)
	}
	surface, err := codemode.Load(nil)
	if err != nil {
		t.Fatalf("load the surface: %v", err)
	}
	started := time.Now()
	origin := options.startedMS
	if origin == 0 {
		origin = started.UnixMilli()
	}
	source := guestShim + options.prelude + guestBoot(script, origin) + surface.Prelude()
	timeout := options.timeout
	if timeout == 0 {
		timeout = 30 * time.Second
	}
	ctx, cancel := context.WithTimeout(context.Background(), timeout)
	defer cancel()

	toGuestR, toGuestW, err := os.Pipe()
	if err != nil {
		t.Fatal(err)
	}
	fromGuestR, fromGuestW, err := os.Pipe()
	if err != nil {
		t.Fatal(err)
	}
	command := exec.CommandContext(ctx, node, "-") // #nosec G204 -- the test's own node
	command.Stdin = strings.NewReader(source)
	var out bytes.Buffer
	command.Stdout, command.Stderr = &out, &out
	command.ExtraFiles = []*os.File{toGuestR, fromGuestW} // descriptors 3 and 4
	command.Env = append(os.Environ(), "BRIDGE_IN=3", "BRIDGE_OUT=4")
	if err = command.Start(); err != nil {
		t.Fatalf("start node: %v", err)
	}
	_ = toGuestR.Close()
	_ = fromGuestW.Close()
	pumped := pumpGuest(ctx, fromGuestR, toGuestW, b)
	_ = fromGuestR.Close()
	_ = toGuestW.Close()
	err = command.Wait()
	status := 0
	var exit *exec.ExitError
	switch {
	case errors.As(err, &exit):
		status = exit.ExitCode()
	case err != nil:
		t.Fatalf("node: %v", err)
	}
	if ctx.Err() != nil {
		t.Fatalf("the guest ran past %s:\n%s", timeout, out.String())
	}
	return &guestRun{broker: b, out: out.String(), pumped: pumped, started: started, status: status}
}

// pumpGuest is Pump over the guest's pipes: one frame answered at a time until the guest closes its end, a frame breaks the
// protocol, or the broker hangs up.
func pumpGuest(ctx context.Context, requests io.Reader, replies io.WriteCloser, b *Broker) Pumped {
	for {
		body, err := readFrame(requests, maxRequest)
		switch {
		case errors.Is(err, io.EOF):
			return Pumped{}
		case err != nil && strings.Contains(err.Error(), "exceeds byte limit"):
			return Pumped{Protocol: true}
		case errors.Is(err, io.ErrUnexpectedEOF):
			return Pumped{Protocol: true}
		case err != nil:
			return Pumped{Bridge: err}
		}
		if !json.Valid(body) {
			return Pumped{Protocol: true}
		}
		reply, hangup := b.Handle(ctx, body)
		if err = writeFrame(replies, reply, maxReply); err != nil {
			if strings.Contains(err.Error(), "exceeds byte limit") {
				return Pumped{Protocol: true}
			}
			return Pumped{Bridge: err}
		}
		if hangup {
			return Pumped{}
		}
	}
}

// result is the run's JSON result as Run builds it from a worker that ended like node did (run_script's reply): the guest's
// status, output and frame exchange through finish. Node's uncaught-error text is not QuickJS's (no "at <run>:N"), so a
// script error's message is the error line alone.
func (g *guestRun) result(t *testing.T, req *Request) runjson.Object { //nolint:unparam // a test may give the run its own request
	t.Helper()
	if req == nil {
		req = &Request{}
	}
	if req.Timeout == 0 {
		req.Timeout = DefaultTimeoutS
	}
	ctx := context.Background()
	g.broker.Teardown(ctx)
	return finish(ctx, &Env{State: g.broker.opts.State}, g.broker, &finished{runID: g.broker.opts.RunID, req: req, started: g.started,
		status: g.status, stdout: []byte(g.out), ended: g.pumped, outCap: MaxOutTokens * 4, maxCalls: g.broker.opts.MaxCalls})
}

// value decodes the script's printed return value (its last line of output).
func (g *guestRun) value(t *testing.T) jsonValue {
	t.Helper()
	if g.status != 0 {
		t.Fatalf("the guest exited %d:\n%s", g.status, g.out)
	}
	text := strings.TrimSpace(g.out)
	if at := strings.LastIndexByte(text, '\n'); at >= 0 {
		text = text[at+1:]
	}
	v, err := runjson.Decode([]byte(text))
	if err != nil {
		t.Fatalf("the guest printed no JSON value (%v):\n%s", err, g.out)
	}
	return v
}

// firstFailure is the failure that ends the run (Python's broker.first_failure), nil when none.
func (g *guestRun) firstFailure() runjson.Object {
	return g.broker.Outcome().FirstFailed
}

// guestReply is one fake reply: a fixed object (copied on every call) or a function of the call's argv.
type guestReply = any

// fakeDevice is test_codemode_failures.Device: replies by verb (the word after --json and --device NAME); records every
// verb it was asked for. A tap by label is told from a tap at a point as "tap-label" (the label follows a `--`).
type fakeDevice struct {
	replies map[string]guestReply
	verbs   []string
	argvs   [][]string
	opts    []CallOptions
	mu      sync.Mutex
}

// newDevice is Device(**replies): look answers a screen with Home and Go unless replaced.
func newDevice(replies map[string]guestReply) *fakeDevice {
	all := map[string]guestReply{"look": uiTree("Home", "Go")}
	for k, v := range replies {
		all[k] = v
	}
	return &fakeDevice{replies: all}
}

// verbOf is the CLI verb of an inner call's argv: the first word past --json and --device NAME.
func verbOf(argv []string) (verb string, rest []string) {
	for i := 0; i < len(argv); i++ {
		switch {
		case argv[i] == "--json":
		case argv[i] == "--device":
			i++
		case strings.HasPrefix(argv[i], "--device="):
		default:
			return argv[i], argv[i+1:]
		}
	}
	return "", []string{}
}

func (d *fakeDevice) Call(_ context.Context, argv []string, opts CallOptions) jsonValue {
	verb, rest := verbOf(argv)
	if verb == "tap" && slices.Contains(rest, "--") {
		verb = "tap-label"
	}
	d.mu.Lock()
	d.verbs = append(d.verbs, verb)
	d.argvs = append(d.argvs, slices.Clone(argv))
	d.opts = append(d.opts, opts)
	reply, ok := d.replies[verb]
	d.mu.Unlock()
	switch r := reply.(type) {
	case func([]string) jsonValue:
		return r(argv)
	case runjson.Object:
		return copyJSON(r)
	case nil:
		if ok {
			return nil
		}
		return runjson.Object{"ok": true, "cmd": verb}
	default:
		return copyJSON(r)
	}
}

// asked is every verb the device was asked for, in order.
func (d *fakeDevice) asked() []string {
	d.mu.Lock()
	defer d.mu.Unlock()
	return slices.Clone(d.verbs)
}

// count is how often the device was asked for verb.
func (d *fakeDevice) count(verb string) int {
	n := 0
	for _, v := range d.asked() {
		if v == verb {
			n++
		}
	}
	return n
}

// calls is every argv the device was given.
func (d *fakeDevice) calls() [][]string {
	d.mu.Lock()
	defer d.mu.Unlock()
	return slices.Clone(d.argvs)
}

// copyJSON is a deep copy of a JSON value (each call gets its own reply, as Python's dict(reply) does for the top level).
func copyJSON(v jsonValue) jsonValue {
	decoded, err := runjson.Decode(runjson.Encode(v))
	if err != nil {
		return v
	}
	return decoded
}

// uiTree is test_codemode_failures.tree: a ui-tree reply of visible buttons with these labels.
func uiTree(labels ...string) runjson.Object {
	nodes := make([]any, len(labels))
	for i, label := range labels {
		nodes[i] = runjson.Object{"i": i, "p": -1, "cls": "UIButton", "label": label, "vis": true, "button": true, "c": []any{100, 40 + i*30}}
	}
	return runjson.Object{"ok": true, "cmd": "ui-tree", "nodes": nodes, "truncated": false, "screen": []any{390, 844}}
}

// missReply is test_codemode_failures.MISS: a tap by label that found nothing.
func missReply() runjson.Object {
	return runjson.Object{"ok": false, "cmd": "tap-label", "error": "not-found", "message": `"Definitely Not Here 123" is not visible`}
}

// jsonEqual compares two JSON values by their encoding (numbers by value).
func jsonEqual(t *testing.T, got, want jsonValue) bool {
	t.Helper()
	g, err := runjson.Decode(runjson.Encode(got))
	if err != nil {
		t.Fatalf("encode %v: %v", got, err)
	}
	w, err := runjson.Decode(runjson.Encode(want))
	if err != nil {
		t.Fatalf("encode %v: %v", want, err)
	}
	return bytes.Equal(runjson.Encode(g), runjson.Encode(w))
}

// TestGuestBridgeRoundTrip checks the bridge itself: a call reaches the broker in the worker's frames and its reply comes back.
func TestGuestBridgeRoundTrip(t *testing.T) {
	device := newDevice(nil)
	run := runGuest(t, `const r = d.tap({x: 1, y: 2}); return {ok: r.ok, cmd: r.cmd}`, device, nil)
	if got := run.value(t); !jsonEqual(t, got, runjson.Object{"ok": true, "cmd": "tap"}) {
		t.Fatalf("value %v", got)
	}
	if got := device.calls(); len(got) != 1 || !slices.Equal(got[0], []string{"--json", "--device", "d1", "tap", "1.0", "2.0"}) {
		t.Fatalf("calls %q", got)
	}
	if run.pumped.Bridge != nil || run.pumped.Protocol {
		t.Fatalf("pumped %+v", run.pumped)
	}
}
