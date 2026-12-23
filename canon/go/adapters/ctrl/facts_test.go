package ctrl

import (
	"context"
	"encoding/binary"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net"
	"strings"
	"sync"
	"testing"
)

// asking is a control server that asks the core for the session's record whenever a request does not bring it.
type asking struct {
	asked    map[string]int
	facts    string // what its ping says of "facts": empty for a server from before it
	mu       sync.Mutex
	requests int
	dials    int
}

func (a *asking) dial(context.Context) (net.Conn, error) {
	local, remote := net.Pipe()
	a.mu.Lock()
	a.dials++
	a.mu.Unlock()
	go a.serve(remote)
	return local, nil
}

func (a *asking) serve(conn net.Conn) {
	defer func() { _ = conn.Close() }()
	for {
		var header [4]byte
		if _, err := io.ReadFull(conn, header[:]); err != nil {
			return
		}
		body := make([]byte, binary.BigEndian.Uint32(header[:]))
		if _, err := io.ReadFull(conn, body); err != nil {
			return
		}
		var req request
		if json.Unmarshal(body, &req) != nil || len(body) > maxRequest && (req.Method != "plan" || len(body) > maxPlanRequest) {
			return
		}
		a.mu.Lock()
		a.requests++
		if req.Session == nil && req.Method != "present_wait" { // that one reads no record
			a.asked[req.Method]++
		}
		known := a.facts != "" || req.Session == nil
		a.mu.Unlock()
		if !known {
			return // a server from before it closes on a member it does not know
		}
		result := map[string]string{"tree": `{"nodes":[]}`, "present_wait": `{"count":null}`, "plan": `{"plan":1,"injector":"done"}`}[req.Method]
		if req.Method == "ping" {
			result = `{"v":2,"session":"test","epoch":"00000000000000000000000000000000","generation":4,"plan":1` + a.facts + `}`
		}
		reply := []byte(fmt.Sprintf(`{"jsonrpc":"2.0","id":%d,"result":%s}`, req.ID, result))
		binary.BigEndian.PutUint32(header[:], uint32(len(reply))) //nolint:gosec // fixed test reply
		if _, err := conn.Write(append(header[:], reply...)); err != nil {
			return
		}
	}
}

// aTap makes the requests of a tap on the button of the tap before, as the core makes them: the tap's own connection, one observer
// opened for the wait, whose fenced reads each have a connection, and the plan.
func aTap(t *testing.T, a *asking, facts Facts) (asked int) {
	t.Helper()
	a.asked = map[string]int{}
	tap := NewPersistent(a.dial)
	defer tap.Retire()
	tap.Facts = facts
	identity, err := tap.ConnectedIdentity(t.Context())
	if err != nil {
		t.Fatal(err)
	}
	seen, observer, err := Client{Dial: a.dial, Facts: facts}.Identify(t.Context())
	if err != nil || seen != identity {
		t.Fatal(seen, err)
	}
	observer.SingleConnectionFence = true
	for range 3 {
		if _, err := observer.Tree(t.Context(), identity, false, true); err != nil {
			t.Fatal(err)
		}
	}
	for range 20 {
		if _, err := observer.PresentWait(t.Context(), identity, 7, 50); err != nil {
			t.Fatal(err)
		}
	}
	if _, err := tap.Bind(identity).Call(t.Context(), "plan", json.RawMessage(`{}`)); err != nil {
		t.Fatal(err)
	}
	a.mu.Lock()
	defer a.mu.Unlock()
	for _, n := range a.asked {
		asked += n
	}
	return asked
}

// The count of a tap: how often its requests make the server ask the core for the session's record. It was once for each of them.
func TestATapAsksForTheRecordOnceForEachServerItMeets(t *testing.T) {
	reads := 0
	facts := func(context.Context) json.RawMessage {
		reads++
		return json.RawMessage(`{"id":"test","state":"ready"}`)
	}
	now := &asking{facts: `,"facts":1`}
	if asked := aTap(t, now, facts); asked != 2 { // the first ping of the tap's connection and of the observer: not known yet
		t.Fatalf("%d of %d requests asked for the record (%v), want 2", asked, now.requests, now.asked)
	}
	if want := now.requests - 2; reads != want { // each request brings the record as it is then, never one read before
		t.Fatalf("the record was read %d times for %d requests, want %d", reads, now.requests, want)
	}
	before := &asking{}
	if asked := aTap(t, before, facts); asked != before.requests-20 { // all but the waits: as it was, and no request it closes on
		t.Fatalf("a server from before it: %d of %d requests asked", asked, before.requests)
	}
	if now.requests != before.requests || now.dials != before.dials {
		t.Fatalf("requests %d and %d, dials %d and %d", now.requests, before.requests, now.dials, before.dials)
	}
}

// A record that cannot be read here is asked for by the server, as before.
func TestNoRecordHereLeavesTheServerToAsk(t *testing.T) {
	a := &asking{facts: `,"facts":1`}
	if asked := aTap(t, a, func(context.Context) json.RawMessage { return nil }); asked != a.requests-20 {
		t.Fatalf("%d of %d requests asked", asked, a.requests)
	}
}

// The record counts toward the frame's limit. A request that fits only without it goes without it, and the server asks for the
// record as before; one that does not fit without it is refused as before.
func TestARequestThatFitsOnlyWithoutTheRecordGoesWithoutIt(t *testing.T) {
	facts := json.RawMessage(`{"id":"test","state":"ready","run":"/state/runs/test","t_up":10.25,"generation":4}`)
	for method, limit := range map[string]int{"tree": maxRequest, "plan": maxPlanRequest} {
		size := func(pad int, with json.RawMessage) (json.RawMessage, int) {
			params := json.RawMessage(`{"pad":"` + strings.Repeat("x", pad) + `"}`)
			payload, err := json.Marshal(request{Protocol: "2.0", Method: method, Params: params, Session: with, ID: 2, Version: 2})
			if err != nil {
				t.Fatal(err)
			}
			return params, len(payload)
		}
		_, empty := size(0, nil)
		_, brings := size(0, facts)
		for _, c := range []struct {
			name  string
			pad   int
			asked int
			fails bool
		}{
			{name: "fits with the record", pad: limit - brings},
			{name: "one byte too long with it", pad: limit - brings + 1, asked: 1},
			{name: "just fits without it", pad: limit - empty, asked: 1},
			{name: "too long without it", pad: limit - empty + 1, fails: true},
		} {
			a := &asking{facts: `,"facts":1`, asked: map[string]int{}}
			client := NewPersistent(a.dial)
			client.Facts = func(context.Context) json.RawMessage { return facts }
			params, _ := size(c.pad, nil)
			_, err := client.Call(t.Context(), method, params) // its connection's ping is request 1
			client.Retire()
			a.mu.Lock()
			asked := a.asked[method]
			a.mu.Unlock()
			if c.fails != errors.Is(err, ErrProtocol) || !c.fails && err != nil || asked != c.asked {
				t.Errorf("%s, %s: error %v, the server asked %d times, want %d", method, c.name, err, asked, c.asked)
			}
		}
	}
}
