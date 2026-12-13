package main

import (
	"context"
	"encoding/json"
	"strings"
	"sync"
	"testing"
	"time"

	"frostline/api/wire"
	"frostline/service"
)

// settleBox is the pipeline with a swipe that answers after delivery and leaves its settle watch to the server, and a look that
// prints one reply object. gate holds the watch open until the test lets it end.
type settleBox struct {
	sock  string
	gate  chan struct{}
	order []string
	mu    sync.Mutex
}

func (b *settleBox) seen() string {
	b.mu.Lock()
	defer b.mu.Unlock()
	return strings.Join(b.order, ",")
}

func (b *settleBox) note(what string) {
	b.mu.Lock()
	defer b.mu.Unlock()
	b.order = append(b.order, what)
}

func newSettleBox(t *testing.T, watch func(context.Context) *service.Tail) *settleBox {
	t.Helper()
	b := &settleBox{gate: make(chan struct{})}
	swipe := func(_ context.Context, c *service.Request) (service.Reply, error) {
		b.note("swipe answers")
		c.Track(func(ctx context.Context) *service.Tail {
			select {
			case <-b.gate:
			case <-ctx.Done():
				return nil
			}
			b.note("settle ends")
			return watch(ctx)
		})
		_, _ = c.Stdout.Write([]byte(`{"ok":true,"settled":false}` + "\n"))
		return service.Reply{Result: json.RawMessage(`{"ok":true,"settled":false}`)}, nil
	}
	look := func(_ context.Context, c *service.Request) (service.Reply, error) {
		b.note("look runs")
		_, _ = c.Stdout.Write([]byte(`{"ok":true,"labels":[]}` + "\n"))
		return service.Reply{Result: json.RawMessage(`{"ok":true,"labels":[]}`)}, nil
	}
	natives, err := service.NewNatives(
		service.Native{Name: "swipe", Handle: swipe, Repeat: service.Journaled},
		service.Native{Name: "look", Handle: look, Usage: service.NoUsage, Repeat: service.ReadOnly})
	if err != nil {
		t.Fatal(err)
	}
	b.sock, _, _ = walkBox(t, natives)
	return b
}

// answered is roundTrip up to the exit frame: the server keeps the connection open while a settle goes on after it, and a caller
// does not wait for that.
func answered(t *testing.T, sock string, c wire.Call) reply { //nolint:gocritic // a test helper
	t.Helper()
	w := dial(t, sock)
	must(t, w.Send(c))
	var r reply
	for r.exit == nil {
		f, files, err := w.Recv()
		for _, f := range files {
			_ = f.Close()
		}
		if err != nil {
			t.Fatalf("the call ended without an exit frame: %v (out %q)", err, r.out)
		}
		switch v := f.(type) {
		case wire.Accepted:
			r.accepted = true
		case wire.Out:
			r.out += string(v.B64)
		case wire.Err:
			r.errText += string(v.B64)
		case wire.Exit:
			r.exit = &v
		}
	}
	return r
}

func previousOf(t *testing.T, r reply) map[string]any {
	t.Helper()
	var out struct {
		Previous map[string]any `json:"previous_input"`
	}
	if err := json.Unmarshal([]byte(strings.TrimSpace(r.out)), &out); err != nil {
		t.Fatalf("%q: %v", r.out, err)
	}
	return out.Previous
}

const swipeArgs = `{"x1":200,"y1":700,"x2":200,"y2":300,"ms":300}`

// The input's reply does not wait for its settle; the next look on the device does, and carries what the settle found.
func TestTheNextLookWaitsForTheSettleAndCarriesItsEffect(t *testing.T) {
	t.Parallel()
	b := newSettleBox(t, func(context.Context) *service.Tail {
		return &service.Tail{JSON: json.RawMessage(`{"cmd":"swipe","settled":true,"effect":{"navigated":true}}`), Line: "  ↳ previous swipe: navigated"}
	})
	first := answered(t, b.sock, call("swipe", "d1", swipeArgs, nil))
	if first.exit == nil || first.exit.Code != 0 || previousOf(t, first) != nil {
		t.Fatalf("swipe: %+v %q", first.exit, first.out)
	}
	got := make(chan reply, 1)
	go func() { got <- answered(t, b.sock, call("look", "d1", `{}`, nil)) }()
	select {
	case r := <-got:
		t.Fatalf("the look did not wait for the settle: %q", r.out)
	case <-time.After(300 * time.Millisecond):
	}
	close(b.gate)
	r := <-got
	prev := previousOf(t, r)
	if prev["cmd"] != "swipe" || prev["settled"] != true {
		t.Fatalf("previous_input %v in %q", prev, r.out)
	}
	if order := b.seen(); order != "swipe answers,settle ends,look runs" {
		t.Fatalf("order %s", order)
	}
	// Taken once: the look after it carries nothing.
	again := answered(t, b.sock, call("look", "d1", `{}`, nil))
	if previousOf(t, again) != nil {
		t.Fatalf("carried twice: %q", again.out)
	}
}

// A device is its own: a look on another device neither waits for the settle nor carries it.
func TestALookOnAnotherDeviceDoesNotWaitOrCarry(t *testing.T) {
	t.Parallel()
	b := newSettleBox(t, func(context.Context) *service.Tail { return &service.Tail{JSON: json.RawMessage(`{"cmd":"swipe"}`)} })
	answered(t, b.sock, call("swipe", "d1", swipeArgs, nil))
	r := answered(t, b.sock, call("look", "d2", `{}`, nil))
	if r.exit == nil || r.exit.Code != 0 || previousOf(t, r) != nil {
		t.Fatalf("%+v %q", r.exit, r.out)
	}
	close(b.gate)
}

// A typed reply (MCP and Code Mode) carries the effect in its result object.
func TestATypedReplyCarriesThePreviousInput(t *testing.T) {
	t.Parallel()
	b := newSettleBox(t, func(context.Context) *service.Tail {
		return &service.Tail{JSON: json.RawMessage(`{"cmd":"swipe","settled":true}`)}
	})
	answered(t, b.sock, call("swipe", "d1", swipeArgs, nil))
	close(b.gate)
	c := call("look", "d1", `{}`, nil)
	c.Reply = wire.ReplyTyped
	r := answered(t, b.sock, c)
	var result struct {
		Previous map[string]any `json:"previous_input"`
	}
	if r.exit == nil || json.Unmarshal(r.exit.Result, &result) != nil || result.Previous["cmd"] != "swipe" {
		t.Fatalf("%+v", r.exit)
	}
}

// A person at a terminal reads one line before the reply.
func TestAHumanReplyCarriesTheLine(t *testing.T) {
	t.Parallel()
	b := newSettleBox(t, func(context.Context) *service.Tail {
		return &service.Tail{JSON: json.RawMessage(`{"cmd":"swipe"}`), Line: "  ↳ previous swipe: navigated"}
	})
	answered(t, b.sock, call("swipe", "d1", swipeArgs, nil))
	close(b.gate)
	c := call("look", "d1", `{}`, nil)
	c.Output = wire.OutputHuman
	r := answered(t, b.sock, c)
	if !strings.HasPrefix(r.out, "  ↳ previous swipe: navigated\n") {
		t.Fatalf("%q", r.out)
	}
}

// A watch that ends with nothing to say (the session changed under it) leaves the next call as it was.
func TestAWatchThatFoundNothingCarriesNothing(t *testing.T) {
	t.Parallel()
	b := newSettleBox(t, func(context.Context) *service.Tail { return nil })
	answered(t, b.sock, call("swipe", "d1", swipeArgs, nil))
	close(b.gate)
	r := answered(t, b.sock, call("look", "d1", `{}`, nil))
	if r.exit == nil || r.exit.Code != 0 || previousOf(t, r) != nil {
		t.Fatalf("%+v %q", r.exit, r.out)
	}
}

// inputBox is the pipeline with the four input verbs, each answering at once and leaving a settle watch that gate holds open: the
// next input on the device must not reach its handler until that watch ends.
func inputBox(t *testing.T) *settleBox {
	t.Helper()
	b := &settleBox{gate: make(chan struct{})}
	input := func(_ context.Context, c *service.Request) (service.Reply, error) {
		b.note(string(c.Verb) + " " + string(c.RequestID) + " answers")
		c.Track(func(ctx context.Context) *service.Tail {
			select {
			case <-b.gate:
			case <-ctx.Done():
				return nil
			}
			b.note("settle ends")
			return &service.Tail{JSON: json.RawMessage(`{"cmd":"` + string(c.Verb) + `","settled":true}`)}
		})
		_, _ = c.Stdout.Write([]byte(`{"ok":true,"settled":false}` + "\n"))
		return service.Reply{Result: json.RawMessage(`{"ok":true,"settled":false}`)}, nil
	}
	var natives []service.Native
	for _, verb := range []string{"tap", "type", "swipe", "key"} {
		natives = append(natives, service.Native{Name: verb, Handle: input, Repeat: service.Journaled})
	}
	registered, err := service.NewNatives(natives...)
	if err != nil {
		t.Fatal(err)
	}
	b.sock, _, _ = walkBox(t, registered)
	return b
}

// An input answers at its first effect and the rest of its settle runs under the device's turn: the next input on the device, of
// every kind, is not delivered until that settle ends, from the CLI (a text reply) and from Code Mode (a typed reply). So no input
// lands on a screen that still moves from the one before it.
func TestTheNextInputWaitsForTheLastInputsSettle(t *testing.T) {
	t.Parallel()
	next := map[string]struct{ verb, args string }{
		"tap by label": {"tap", `{"x":"General"}`},
		"tap by point": {"tap", `{"x":200,"y":400}`},
		"type":         {"type", `{"text":"hi"}`},
		"swipe":        {"swipe", swipeArgs},
		"key":          {"key", `{"name":"return"}`},
		"back":         {"key", `{"name":"back"}`},
	}
	for name, in := range next {
		for _, mode := range []wire.ReplyMode{wire.ReplyText, wire.ReplyTyped} {
			t.Run(name+"/"+string(mode), func(t *testing.T) {
				t.Parallel()
				b := inputBox(t)
				first := call("swipe", "d1", swipeArgs, nil)
				first.ID, first.Reply = "first", mode
				if r := answered(t, b.sock, first); r.exit == nil || r.exit.Code != 0 {
					t.Fatalf("first input: %+v %q", r.exit, r.out)
				}
				second := call(in.verb, "d1", in.args, nil)
				second.ID, second.Reply = "second", mode
				got := make(chan reply, 1)
				go func() { got <- answered(t, b.sock, second) }()
				select {
				case r := <-got:
					t.Fatalf("%s was delivered while the last input's settle ran: %q (%s)", name, r.out, b.seen())
				case <-time.After(300 * time.Millisecond):
				}
				close(b.gate)
				if r := <-got; r.exit == nil || r.exit.Code != 0 {
					t.Fatalf("%s: %+v %q", name, r.exit, r.out)
				}
				if order, want := b.seen(), "swipe first answers,settle ends,"+in.verb+" second answers"; !strings.HasPrefix(order, want) {
					t.Fatalf("order %s, want %s", order, want)
				}
			})
		}
	}
}
