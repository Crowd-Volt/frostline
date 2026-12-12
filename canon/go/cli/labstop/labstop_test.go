package labstop

import (
	"bytes"
	"context"
	"encoding/json"
	"fmt"
	"io"
	"net"
	"os"
	"path/filepath"
	"strings"
	"sync"
	"testing"
	"time"

	"frostline/api/local"
	"frostline/api/wire"
	clocal "frostline/cli/local"
	"frostline/ports"
	lv "frostline/service/verbs/lifecycle"
)

// fakeStore is the account core's `_session` verb over a map of records: what each call asked, and its answer.
type fakeStore struct {
	docs  map[string]string
	runs  map[string]string
	calls []map[string]string
	mu    sync.Mutex
}

// serve listens at sock as the core does and answers each `_session` call from the store.
func (f *fakeStore) serve(t *testing.T, sock string) {
	t.Helper()
	var lc net.ListenConfig
	ln, err := lc.Listen(context.Background(), "unix", sock)
	if err != nil {
		t.Fatal(err)
	}
	if ul, ok := ln.(*net.UnixListener); !ok || local.PassSenders(ul) != nil {
		t.Fatal("cannot pass senders on the fake core's listener")
	}
	done := make(chan struct{})
	go func() {
		defer close(done)
		for {
			c, aerr := ln.Accept()
			if aerr != nil {
				return
			}
			unix, _ := c.(*net.UnixConn)
			conn, cerr := wire.NewServerConn(unix, time.Now().Add(10*time.Second))
			if cerr != nil {
				_ = c.Close()
				continue
			}
			if frame, _, rerr := conn.Recv(); rerr == nil {
				if call, ok := frame.(wire.Call); ok {
					_ = conn.Send(f.answer(&call))
				}
			}
			_ = unix.SetReadDeadline(time.Now().Add(5 * time.Second))
			_, _ = io.Copy(io.Discard, unix)
			_ = conn.Close()
		}
	}()
	t.Cleanup(func() { _ = ln.Close(); <-done })
}

func (f *fakeStore) answer(call *wire.Call) wire.Exit {
	f.mu.Lock()
	defer f.mu.Unlock()
	var args map[string]string
	if call.Verb != "_session" || call.Reply != wire.ReplyTyped || json.Unmarshal(call.Args, &args) != nil {
		return wire.Exit{Code: 2, Error: &wire.Error{Code: wire.CodeUsage, Message: "not a session call"}}
	}
	f.calls = append(f.calls, args)
	doc := func(raw string) wire.Exit {
		if raw == "" {
			raw = "null"
		}
		return wire.Exit{Result: json.RawMessage(`{"doc":` + raw + `,"rev":1}`)}
	}
	switch args["action"] {
	case "get":
		return doc(f.docs[args["device"]])
	case "run-get":
		return doc(f.runs[args["device"]])
	case "merge":
		stored, patch := map[string]any{}, map[string]any{}
		var fields []string
		if json.Unmarshal([]byte(f.docs[args["device"]]), &stored) != nil || json.Unmarshal([]byte(args["doc"]), &patch) != nil ||
			json.Unmarshal([]byte(args["fields"]), &fields) != nil || stored == nil || stored["id"] != patch["id"] {
			return wire.Exit{Result: json.RawMessage(`{"wrote":false,"rev":1}`)}
		}
		for _, k := range fields {
			stored[k] = patch[k]
		}
		merged, _ := json.Marshal(stored)
		f.docs[args["device"]] = string(merged)
		return wire.Exit{Result: json.RawMessage(`{"wrote":true,"rev":2}`)}
	}
	return wire.Exit{Code: 2, Error: &wire.Error{Code: wire.CodeUsage, Message: "usage: _session"}}
}

// coreAt makes this account's core socket a fake store's ($XDG_RUNTIME_DIR/frostline/core.sock).
func coreAt(t *testing.T, f *fakeStore) {
	t.Helper()
	dir, err := os.MkdirTemp("", "ls") // a short path: a socket's name has 108 bytes
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = os.RemoveAll(dir) })
	if err := os.MkdirAll(filepath.Join(dir, "frostline"), 0o700); err != nil {
		t.Fatal(err)
	}
	t.Setenv("XDG_RUNTIME_DIR", dir)
	if f != nil {
		f.serve(t, clocal.CoreSocketPath())
	}
}

// The records are the core's `_session` verb's, as frostline_sessions asks it: get and run-get name the key, a merge sends the
// document, its fields and what it expects as JSON text, and a refusal is an error, never an empty record.
func TestTheRecordsAreTheCoresSessionVerb(t *testing.T) {
	f := &fakeStore{docs: map[string]string{"@solo": `{"id":"s1","state":"ready"}`}, runs: map[string]string{"s0": `{"id":"s0"}`}}
	coreAt(t, f)
	s := Sessions{Client: clocal.Client{Socket: clocal.CoreSocketPath()}}
	raw, found, err := s.Get(t.Context(), "@solo")
	if err != nil || !found || !strings.Contains(string(raw), `"s1"`) {
		t.Fatalf("get: %s %v %v", raw, found, err)
	}
	if _, found, err = s.Get(t.Context(), "d1"); err != nil || found {
		t.Fatalf("get of nothing: %v %v", found, err)
	}
	if raw, found, err = s.RunSession(t.Context(), "s0"); err != nil || !found || string(raw) != `{"id":"s0"}` {
		t.Fatalf("run-get: %s %v %v", raw, found, err)
	}
	wrote, err := s.Merge(t.Context(), "@solo", []byte(`{"id":"s1","stop_by":{"why":"x"}}`), []string{"stop_by"},
		map[string]json.RawMessage{"id": json.RawMessage(`"s1"`)})
	f.mu.Lock()
	stored, last := f.docs["@solo"], f.calls[len(f.calls)-1]
	f.mu.Unlock()
	if err != nil || !wrote || !strings.Contains(stored, `"stop_by":{"why":"x"}`) {
		t.Fatalf("merge: %v %v %s", wrote, err, stored)
	}
	if last["fields"] != `["stop_by"]` || last["expect"] != `{"id":"s1"}` || last["device"] != "@solo" {
		t.Fatalf("merge asked %v", last)
	}
	if _, _, err := (Sessions{Client: clocal.Client{Socket: clocal.CoreSocketPath()}}).doc(t.Context(), "nope", "x"); err == nil ||
		!strings.Contains(err.Error(), "usage: _session") {
		t.Fatalf("a refused call: %v", err)
	}
}

// noStop is a Stopper for an entry whose stop finds nothing to do: any step it is asked is a failure of the test, but a reap
// when reaps is set (it counts them).
type noStop struct {
	ports.RuntimeStops
	t     *testing.T
	reaps *int
}

func (n noStop) Begin(context.Context, ports.RunAs, ports.StopSpec) (ports.StopBegin, error) {
	if n.reaps == nil {
		n.t.Error("begin")
	}
	return ports.StopBegin{}, nil
}

func (n noStop) End(context.Context, ports.RunAs) error {
	if n.reaps == nil {
		n.t.Error("end")
	}
	return nil
}
func (n noStop) Refuse(context.Context, ports.RunAs, ports.StopSpec, string) error {
	n.t.Error("refuse")
	return nil
}
func (n noStop) Ask(context.Context, ports.RunAs, ports.StopSpec, string) (ports.StopAsk, error) {
	n.t.Error("ask")
	return ports.StopAsk{}, nil
}
func (n noStop) Reap(context.Context, ports.RunAs, ports.StopSpec, string) (ports.Teardown, error) {
	if n.reaps == nil {
		n.t.Error("reap")
		return ports.Teardown{}, nil
	}
	*n.reaps++
	return ports.Teardown{Report: ports.Report{"ok": json.RawMessage("true"), "already": json.RawMessage("true")}}, nil
}
func (n noStop) Finish(context.Context, ports.RunAs, ports.StopSpec, string, *ports.StopFinish) (ports.Teardown, error) {
	n.t.Error("finish")
	return ports.Teardown{}, nil
}
func (n noStop) AllBegin(context.Context, ports.RunAs) (ports.AllBegun, error) {
	n.t.Error("all-begin")
	return ports.AllBegun{}, nil
}
func (n noStop) ReleaseStable(context.Context, ports.RunAs) json.RawMessage {
	n.t.Error("release-stable")
	return nil
}

func run(t *testing.T, args ...string) (int, map[string]any, string, string) {
	t.Helper()
	return runWith(t, noStop{t: t}, args...)
}

func runWith(t *testing.T, stop noStop, args ...string) (int, map[string]any, string, string) {
	t.Helper()
	var out bytes.Buffer
	var state, runs string
	code := Main(t.Context(), args, &out, func(st, rn string, rec lv.DownSessions, _ func(context.Context, string) ([]byte, bool, error)) *lv.Down {
		state, runs = st, rn
		return &lv.Down{Sessions: rec, Stopper: stop}
	})
	var answer map[string]any
	if err := json.Unmarshal(out.Bytes(), &answer); err != nil || strings.Count(out.String(), "\n") != 1 {
		t.Fatalf("not one JSON object: %q", out.String())
	}
	return code, answer, state, runs
}

// The entry prints one JSON object: a session that is not the tree's is nothing to stop (exit 0), on the state and runs it was
// given; a core that does not answer is a failed stop (exit 1); words it does not take are a usage refusal (exit 2).
func TestTheEntryAnswersOneObject(t *testing.T) {
	f := &fakeStore{docs: map[string]string{"@solo": `{"id":"s1","state":"ready","run":"/home/dev/.local/state/frostline/runs/s1"}`}}
	coreAt(t, f)
	code, answer, state, runs := run(t, "--state", "/run/lab/", "--runs", "/run/lab/tree/stack/runs")
	if code != 0 || answer["already"] != true || answer["current"] != "s1" || answer["cmd"] != "lab-down" || answer["seconds"] == nil {
		t.Fatalf("not the tree's: %d %v", code, answer)
	}
	if state != "/run/lab" || runs != "/run/lab/tree/stack/runs" {
		t.Fatalf("wired on %q %q", state, runs)
	}
	coreAt(t, nil)
	if code, answer, _, _ := run(t, "--state", "/s", "--runs", "/r"); code != 1 || answer["ok"] != false || answer["error"] != "internal" ||
		!strings.Contains(fmt.Sprint(answer["message"]), "the session store") {
		t.Fatalf("no core: %d %v", code, answer)
	}
	for _, bad := range [][]string{{}, {"--state", "s", "--runs", "/r"}, {"--state", "/s", "--runs", "/r", "x"},
		{"--state", "/s", "--runs", "/r", "--timeout", "0"}, {"--state", "/s", "--runs", "/r", "--bogus"}} {
		if code, answer, _, _ := run(t, bad...); code != 2 || answer["error"] != "usage" {
			t.Fatalf("%q: %d %v", bad, code, answer)
		}
	}
	// a timeout that is no number of seconds is a usage refusal too: NaN passes a bare `<= 0` check, and a deadline made from it
	// is an undefined conversion
	for _, word := range []string{"NaN", "Inf", "-Inf", "+Inf", "-1", "-0", "0", "0.0", "86401", "1e300"} {
		bad := []string{"--state", "/s", "--runs", "/r", "--timeout", word}
		if code, answer, _, _ := run(t, bad...); code != 2 || answer["error"] != "usage" {
			t.Fatalf("%q: %d %v", bad, code, answer)
		}
	}
}

// The tree's own session that is over, whose supervisor is gone (the host's judge, which the entry sets: there is no store of its
// own to read one from), is reaped through the account core's record.
func TestTheEntryReapsTheTreesEndedSession(t *testing.T) {
	f := &fakeStore{docs: map[string]string{"@solo": `{"id":"s1","state":"ended","run":"/t/stack/runs/s1","supervisor_pid":2147483646,"supervisor_t":1}`}}
	coreAt(t, f)
	reaps := 0
	code, answer, _, _ := runWith(t, noStop{t: t, reaps: &reaps}, "--state", "/t", "--runs", "/t/stack/runs", "--session", "s1")
	if code != 0 || answer["already"] != true || reaps != 1 {
		t.Fatalf("reap: %d %v %d", code, answer, reaps)
	}
}
