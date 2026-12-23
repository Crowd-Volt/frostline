package main

import (
	"encoding/json"
	"maps"
	"os"
	"path/filepath"
	"testing"
	"time"
)

// callFacts is callV2 with what the core says of the session's record in the request.
func callFacts(t *testing.T, f *fixture, id int, method string, params, session map[string]any) map[string]any {
	t.Helper()
	b, err := frame(map[string]any{"jsonrpc": "2.0", "id": id, "method": method, "params": params, "session": session, "v": 2}, ctrlMaxRequest)
	if err != nil {
		t.Fatal(err)
	}
	if f.conn == nil {
		f.conn = f.dial(t)
	}
	return rawCall(t, f.conn, b)
}

func errorCode(r map[string]any) any {
	e, _ := r["error"].(map[string]any)
	return e["code"]
}

// The core sends what it reads of the session's record with each request. Without it every request asked the core back for the
// same record, over a connection of its own: 75 to 79 times for one tap on the button of the tap before (MEASURED, one device).
func TestARequestThatBringsTheRecordAsksForNone(t *testing.T) {
	f := newFixture(t)
	f.start(t)
	now := map[string]any{"id": "test", "state": "ready", "t_up": 1.5, "context": 12}
	first := callV2(t, f, 1, "ping", map[string]any{})["result"].(map[string]any)
	if n := f.core.asked(); n != 1 {
		t.Fatalf("a ping without the record asked for it %d times, want 1", n)
	}
	for id := 2; id < 42; id++ {
		if r := callFacts(t, f, id, "ping", map[string]any{}, now); r["result"].(map[string]any)["generation"] != 1.0 {
			t.Fatal(r)
		}
	}
	answer(t, f.frames, "frostline-input-plan-1.bin", "frostline-plan-result-1.json", map[string]any{"status": "done"})
	tap := map[string]any{"x": 1, "y": 2, "hold_ms": 0, "rid": "one", "epoch": first["epoch"], "generation": first["generation"]}
	if r := callFacts(t, f, 42, "tap", tap, now); r["result"] == nil {
		t.Fatal(r)
	}
	if n := f.core.asked(); n != 0 {
		t.Fatalf("41 requests that brought the record asked for it %d times", n)
	}
	callV2(t, f, 43, "ping", map[string]any{}) // a core from before this: every request asks, as it did
	callV2(t, f, 44, "ping", map[string]any{})
	if n := f.core.asked(); n != 2 {
		t.Fatalf("two pings without the record asked for it %d times, want 2", n)
	}
}

// The record a request brings is judged as the one asked for is: another session, another start, a relaunch or a generation that is
// not the one on the disk sends nothing.
func TestTheRecordARequestBringsIsJudgedLikeTheOneAskedFor(t *testing.T) {
	f := newFixture(t)
	f.start(t)
	first := callV2(t, f, 1, "ping", map[string]any{})["result"].(map[string]any)
	tap := map[string]any{"x": 1, "y": 2, "hold_ms": 0, "rid": "one", "epoch": first["epoch"], "generation": first["generation"]}
	ready := map[string]any{"id": "test", "state": "ready", "t_up": 1.5, "context": 12}
	id := 1
	for _, c := range []struct {
		change map[string]any
		want   string
	}{
		{map[string]any{"id": "other"}, "no-session"},
		{map[string]any{"t_up": 2.5}, "no-session"},
		{map[string]any{"state": "ended"}, "no-session"},
		{map[string]any{"state": "relaunching"}, "unavailable"},
		{map[string]any{"generation": 2}, "unavailable"},
	} {
		says := maps.Clone(ready)
		maps.Copy(says, c.change)
		for _, method := range []string{"ping", "tap"} {
			params := tap
			if method == "ping" {
				params = map[string]any{}
			}
			id++
			brought := callFacts(t, f, id, method, params, says)
			f.writeSession(t, says)
			id++
			asked := callV2(t, f, id, method, params)
			if errorCode(brought) != c.want || errorCode(asked) != c.want {
				t.Fatalf("%s with %v: %v, and asked for: %v, want %s both", method, c.change, brought, asked, c.want)
			}
		}
	}
	noFile(t, filepath.Join(f.frames, "frostline-input-plan-1.bin"))
}

// Only a version-2 request brings a record, and only an object: anything else closes the connection, as any malformed request does.
func TestAMalformedRecordClosesTheConnection(t *testing.T) {
	f := newFixture(t)
	f.start(t)
	for _, raw := range []string{
		`{"jsonrpc":"2.0","id":1,"method":"ping","params":{},"session":{"id":"test"}}`,
		`{"jsonrpc":"2.0","id":1,"method":"ping","params":{},"session":null,"v":2}`,
		`{"jsonrpc":"2.0","id":1,"method":"ping","params":{},"session":["test"],"v":2}`,
	} {
		b, err := frame(json.RawMessage(raw), ctrlMaxRequest)
		if err != nil {
			t.Fatal(err)
		}
		if r := rawCall(t, f.dial(t), b); r != nil {
			t.Fatalf("%s was answered: %v", raw, r)
		}
	}
}

// A call that waited for its work slot goes by the record as it is when its turn comes, not as it was when it was sent.
func TestACallThatWaitedForItsTurnAsksForTheRecord(t *testing.T) {
	f := newFixture(t)
	f.start(t)
	first := callV2(t, f, 1, "ping", map[string]any{})["result"].(map[string]any)
	for range ctrlMaxWork {
		f.srv.work <- struct{}{}
	}
	done := make(chan map[string]any, 1)
	tap := map[string]any{"x": 1, "y": 2, "hold_ms": 0, "rid": "one", "epoch": first["epoch"], "generation": first["generation"]}
	go func() {
		done <- callFacts(t, f, 2, "tap", tap, map[string]any{"id": "test", "state": "ready", "t_up": 1.5, "context": 12})
	}()
	time.Sleep(5 * ctrlFactsFresh)
	f.writeSession(t, map[string]any{"id": "test", "state": "relaunching", "t_up": 1.5, "context": 12})
	<-f.srv.work
	if r := <-done; errorCode(r) != "unavailable" {
		t.Fatalf("a tap that waited was sent on the record of before: %v", r)
	}
	<-f.srv.work
	if _, err := os.Stat(filepath.Join(f.frames, "frostline-input-plan-1.bin")); err == nil {
		t.Fatal("the plan was written")
	}
}
