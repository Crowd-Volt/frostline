package lifecycleverbs

import (
	"context"
	"encoding/json"
	"maps"
	"slices"
	"strings"
	"sync"
	"testing"
	"time"

	"frostline/api/wire"
	"frostline/domain/lifecycle"
	"frostline/domain/load"
	"frostline/ports"
	"frostline/ports/fake"
	"frostline/service"
	agentsession "frostline/session"
)

// phones is the machine of these tests: its session records, and the runtime that lets a launch in as the real one does.
type phones struct {
	docs    map[string]map[string]any
	changed map[string]chan struct{}
	booted  []string // the devices whose launch was let in
	asked   int      // the asks of the runtime
	mu      sync.Mutex
}

func newPhones(up ...string) *phones {
	p := &phones{docs: map[string]map[string]any{}, changed: map[string]chan struct{}{}}
	for _, key := range up {
		p.start(key, nil)
	}
	return p
}

func (p *phones) start(key string, more map[string]any) {
	p.mu.Lock()
	defer p.mu.Unlock()
	now := float64(time.Now().Unix())
	doc := map[string]any{"id": "run-" + key, "state": "ready", "t_up": now - 240, "bound_end": now + 1200, "supervisor_pid": 1.0,
		"app": map[string]any{"app_name": "Settings.app"}, "started_by": map[string]any{"folder": "/home/me/shop"}}
	if key != soloKey {
		doc["device"] = key
	}
	maps.Copy(doc, more)
	p.docs[key] = doc
	p.wake(key)
}

func (p *phones) end(key string) {
	p.mu.Lock()
	defer p.mu.Unlock()
	if doc := p.docs[key]; doc != nil {
		doc["state"], doc["ended"] = "ended", float64(time.Now().Unix())
	}
	p.wake(key)
}

func (p *phones) wake(key string) {
	if ch := p.changed[key]; ch != nil {
		close(ch)
		delete(p.changed, key)
	}
}

func (p *phones) Changed(key string) <-chan struct{} {
	p.mu.Lock()
	defer p.mu.Unlock()
	if p.changed[key] == nil {
		p.changed[key] = make(chan struct{})
	}
	return p.changed[key]
}

func (p *phones) all(context.Context) (map[string]json.RawMessage, error) {
	p.mu.Lock()
	defer p.mu.Unlock()
	out := map[string]json.RawMessage{}
	for key, doc := range p.docs {
		out[key] = mustRaw(doc)
	}
	return out, nil
}

func (p *phones) Get(ctx context.Context, key string) ([]byte, bool, error) {
	all, _ := p.all(ctx)
	doc, found := all[key]
	return doc, found, nil
}

func (p *phones) Merge(context.Context, string, []byte, []string, map[string]json.RawMessage) (bool, error) {
	return true, nil
}

// boot lets a launch in when no phone keeps it out, as reserve_launch does, and answers as `--no-wait` does then.
func (p *phones) boot(as ports.RunAs, _ *ports.BootSpec) (ports.Launch, error) {
	p.mu.Lock()
	p.asked++
	kept := false
	for key, doc := range p.docs {
		kept = kept || doc["state"] == "ready" && (as.Device == "" || key == soloKey)
	}
	if kept {
		p.mu.Unlock()
		return ports.Launch{}, &ports.StopFailure{Class: "busy", Message: "the box is held", Fields: map[string]json.RawMessage{
			"waits_for": mustRaw("machine"), "next": mustRaw(strings.Replace("frostline --device "+as.Device+" up Demo --queue 1260", "--device  ", "", 1)), "holders": mustRaw([]any{})}}
	}
	p.booted = append(p.booted, as.Device)
	p.mu.Unlock()
	key := as.Device
	if key == "" {
		key = soloKey
	}
	p.start(key, nil)
	return ports.Launch{Done: fake.ReportOf(`{"ok":true,"state":"booting","device":"` + as.Device + `","session":"run-` + key + `"}`)}, nil
}

func (p *phones) up() *Up {
	h := &Up{Runtime: &fake.Runtime{BootFn: p.boot}, Sessions: p, Line: &Line{}, ups: &launches{}}
	h.Reads.Sessions = p.all
	h.Judge = liveJudge
	return h
}

// callUp is one `up Demo --queue 600` of device.
func callUp(t *testing.T, h *Up, device string) (<-chan *service.Reply, *syncText) {
	t.Helper()
	args := queueUpArgs(t, 600)
	said := &syncText{}
	c := &service.Request{Output: wire.OutputJSON, Stdout: &syncText{}, Stderr: said, Args: args, Device: wire.DeviceID(device)}
	out := make(chan *service.Reply, 1)
	go func() {
		reply, err := h.Handle(t.Context(), c)
		if err != nil {
			t.Error(err)
		}
		out <- &reply
	}()
	return out, said
}

// answered is the reply of a call that must have one soon.
func answered(t *testing.T, done <-chan *service.Reply) *service.Reply {
	t.Helper()
	select {
	case reply := <-done:
		return reply
	case <-time.After(10 * time.Second):
		t.Fatal("the up did not answer")
		return nil
	}
}

type syncText struct {
	b  strings.Builder
	mu sync.Mutex
}

func (s *syncText) Write(p []byte) (int, error) {
	s.mu.Lock()
	defer s.mu.Unlock()
	return s.b.Write(p) //nolint:wrapcheck // a builder
}

func (s *syncText) String() string {
	s.mu.Lock()
	defer s.mu.Unlock()
	return s.b.String()
}

func quickLine(t *testing.T) {
	t.Helper()
	again := inLineAgain
	inLineAgain = time.Millisecond
	t.Cleanup(func() { inLineAgain = again })
}

func (p *phones) inLine(t *testing.T, h *Up, n int) {
	t.Helper()
	for end := time.Now().Add(5 * time.Second); time.Now().Before(end); time.Sleep(5 * time.Millisecond) {
		h.Line.mu.Lock()
		waiting := len(h.Line.at)
		h.Line.mu.Unlock()
		if waiting == n {
			return
		}
	}
	t.Fatalf("not %d in line", n)
}

func (p *phones) lets() []string {
	p.mu.Lock()
	defer p.mu.Unlock()
	return slices.Clone(p.booted)
}

// `up --queue` stands in line behind a phone that has the whole machine, says who has it, and starts by itself when that phone
// ends; a phone without a name stands in line behind phones with names the same way.
func TestUpQueueWaitsForTheMachine(t *testing.T) {
	quickLine(t)
	for _, tc := range []struct{ holds, device, says string }{
		{soloKey, "d4", "Settings (started "},
		{soloKey, "", "Settings (started "},
		{"d1", "", "Settings on d1 (started "},
	} {
		p := newPhones(tc.holds)
		h := p.up()
		done, said := callUp(t, h, tc.device)
		p.inLine(t, h, 1)
		row := h.Line.rows(&service.Request{Device: "x"}, time.Now(), func(int, uint64) bool { return true })
		if len(row) != 1 || row[0]["reason"] != load.ReasonMachine {
			t.Fatalf("the list does not show it: %v", row)
		}
		if lets := p.lets(); len(lets) != 0 {
			t.Fatalf("let in beside %s: %v", tc.holds, lets)
		}
		ended := time.Now()
		p.end(tc.holds)
		select {
		case reply := <-done:
			if reply.Err != nil {
				t.Fatalf("%s behind %s: %+v", tc.device, tc.holds, reply.Err)
			}
		case <-time.After(inLineLook):
			t.Fatalf("%q did not start when %s ended", tc.device, tc.holds)
		}
		if lets := p.lets(); len(lets) != 1 || lets[0] != tc.device {
			t.Fatalf("let in: %v", lets)
		}
		if text := said.String(); !strings.Contains(text, "waits in line for the machine, at most until") || !strings.Contains(text, tc.says) ||
			!strings.Contains(text, "from a shell in /home/me/shop") || strings.Count(text, "waits in line") != 1 {
			t.Fatalf("%q behind %s after %s says %q", tc.device, tc.holds, time.Since(ended), text)
		}
	}
}

// While it waits it stands aside for the other calls on its device. A relaunch of the phone that has the machine ends that phone and starts it
// anew: in between nothing keeps the line, and the launch still does not begin before the relaunch has ended. One that ran out of its time,
// or that a down called off, does not wait for that: the down may be what has the turn.
func TestUpInLineStandsAsideAndWaitsForItsTurn(t *testing.T) {
	quickLine(t)
	for _, calledOff := range []bool{false, true} {
		p := newPhones(soloKey)
		h := p.up()
		aside, asked, resumed := make(chan struct{}), make(chan struct{}), make(chan struct{})
		c := &service.Request{Output: wire.OutputJSON, Stdout: &syncText{}, Stderr: &syncText{}, Args: queueUpArgs(t, 600),
			StandAside: func() func() <-chan struct{} {
				close(aside)
				return func() <-chan struct{} { close(asked); return resumed }
			}}
		done := make(chan *service.Reply, 1)
		go func() {
			reply, err := h.Handle(t.Context(), c)
			if err != nil {
				t.Error(err)
			}
			done <- &reply
		}()
		p.inLine(t, h, 1)
		<-aside
		p.end(soloKey) // the relaunch is half way: its phone is gone
		<-asked
		time.Sleep(20 * time.Millisecond)
		if lets := p.lets(); len(lets) != 0 {
			t.Fatalf("let in beside the relaunch: %q", lets)
		}
		if calledOff {
			h.ups.cancel(func(*launch) bool { return true })
		} else {
			close(resumed)
		}
		if reply := answered(t, done); reply.Err != nil != calledOff || len(p.lets()) == 0 != calledOff {
			t.Fatalf("called off %v: %+v, let in %q", calledOff, reply.Err, p.lets())
		}
	}
}

// First come, first served: a phone without a name that came first is not passed by phones with names that come while it waits, which would
// keep it out for ever.
func TestTheLineKeepsItsOrder(t *testing.T) {
	quickLine(t)
	p := newPhones("d1")
	h := p.up()
	solo, _ := callUp(t, h, "")
	p.inLine(t, h, 1)
	named, _ := callUp(t, h, "d2")
	p.inLine(t, h, 2)
	p.end("d1")
	answered(t, solo)
	p.inLine(t, h, 1)
	if lets := p.lets(); !slices.Equal(lets, []string{""}) {
		t.Fatalf("let in: %q", lets)
	}
	p.end(soloKey)
	answered(t, named)
	if lets := p.lets(); !slices.Equal(lets, []string{"", "d2"}) {
		t.Fatalf("let in: %q", lets)
	}
}

// A `down` of the phone that runs is not a word about the launch that waits for it; `down --all`, and a `down` of the device that waits, are.
func TestADownAndTheLine(t *testing.T) {
	quickLine(t)
	for _, tc := range []struct {
		covers       func(*launch) bool
		name, device string
		calledOff    bool
	}{
		{coveredBy("", lifecycle.DownAsk{}), "the running phone's own down", "", false},
		{func(p *launch) bool { return p.device != bgDevice }, "down --all", "", true},
		{coveredBy("", lifecycle.DownAsk{}), "another device's down", "d4", false},
		{coveredBy("d4", lifecycle.DownAsk{}), "the waiting device's down", "d4", true},
	} {
		p := newPhones(soloKey)
		h := p.up()
		done, _ := callUp(t, h, tc.device)
		p.inLine(t, h, 1)
		cancelled := h.ups.cancel(tc.covers)
		if _, over := settled(t.Context(), cancelled, 5*time.Second); !over || len(cancelled) > 0 != tc.calledOff {
			t.Fatalf("%s: %d called off, over %v", tc.name, len(cancelled), over)
		}
		p.end(soloKey)
		reply := answered(t, done)
		if called := reply.Err != nil && strings.Contains(reply.Err.Message, "down stopped the launch"); called != tc.calledOff || len(p.lets()) == 1 == tc.calledOff {
			t.Fatalf("%s: %+v, let in %q", tc.name, reply.Err, p.lets())
		}
	}
}

// A place goes with its call: a caller that went away starts nothing later and keeps nobody waiting.
func TestAPlaceInLineGoesWithItsCall(t *testing.T) {
	quickLine(t)
	p := newPhones(soloKey)
	h := p.up()
	ctx, leave := context.WithCancel(t.Context())
	gone := make(chan struct{})
	go func() {
		defer close(gone)
		c := &service.Request{Output: wire.OutputJSON, Stdout: &syncText{}, Stderr: &syncText{}, Args: queueUpArgs(t, 600)}
		_, _ = h.Handle(ctx, c)
	}()
	p.inLine(t, h, 1)
	leave()
	<-gone
	done, _ := callUp(t, h, "d4")
	p.inLine(t, h, 1)
	p.end(soloKey)
	answered(t, done)
	if lets := p.lets(); !slices.Equal(lets, []string{"d4"}) {
		t.Fatalf("let in: %q", lets)
	}
}

// The refusal says who holds the machine, who started it and until when, whether it is the asking session's own, and
// the next step is this same up in line. It names no way to end a phone, unless that phone is the asking agent's own.
func TestTheRefusalNamesWhoHoldsTheMachine(t *testing.T) {
	quickLine(t)
	fern := func(string) *agentsession.Client { return &agentsession.Client{Name: "claude-code", Project: "fern"} }
	for _, tc := range []struct {
		name, holds, device string
		session             string
		client              func(string) *agentsession.Client
		want                []string
		queue               int
		mine                bool
		own, gone           bool
	}{
		{name: "a shell's phone", holds: soloKey, device: "d4", want: []string{"from a shell in /home/me/shop", "so it has the whole machine", "ends by"}},
		{name: "an agent's phone", holds: soloKey, device: "d4", client: fern, session: "s2", want: []string{"by claude-code in fern"}},
		{name: "the agent's own", holds: soloKey, device: "d4", client: fern, session: "s1", mine: true, want: []string{"yours"}},
		{name: "its app has exited", holds: soloKey, device: "d4", gone: true, want: []string{"its app has exited"}},
		{name: "phones with names", holds: "d1", device: "", want: []string{"a phone without a name needs the whole machine, and 1 phone runs: Settings on d1"}},
		{name: "the kit's own first start", holds: soloKey, own: true, device: "d4", want: []string{"Frostline's own first start of a new kit (started ", "has the whole machine; it ends by itself within minutes"}},
		{name: "the time in line is over", holds: soloKey, device: "d4", queue: 1, want: []string{"It waited 1 s in line"}},
	} {
		p := newPhones(tc.holds)
		if tc.own {
			p.start(tc.holds, map[string]any{"id": "prewarm-20261224T233121-089f53"})
		}
		if tc.gone {
			p.start(tc.holds, map[string]any{"app_exit": map[string]any{"pid": 41}})
		}
		h := p.up()
		args := upArgs(t)
		if tc.queue > 0 {
			args = queueUpArgs(t, tc.queue)
		}
		c := &service.Request{Output: wire.OutputJSON, Stdout: &syncText{}, Stderr: &syncText{}, Args: args, Device: wire.DeviceID(tc.device), AgentClient: tc.client}
		c.Session = tc.session
		c.SetCustody(func(_, caller string) (role, ends string, mine bool) {
			if caller == "s1" {
				return "started", "session", true
			}
			return "", "", true
		}, nil, nil, nil)
		reply, err := h.Handle(t.Context(), c)
		if err != nil || reply.Err == nil {
			t.Fatalf("%s: %+v, %v", tc.name, reply, err)
		}
		for _, want := range tc.want {
			if !strings.Contains(reply.Err.Message, want) {
				t.Errorf("%s: no %q in %q", tc.name, want, reply.Err.Message)
			}
		}
		var said struct {
			Next    string           `json:"next"`
			Hint    string           `json:"hint"`
			Holders []map[string]any `json:"holders"`
		}
		if err = json.Unmarshal(reply.Err.Data, &said); err != nil || len(said.Holders) != 1 {
			t.Fatalf("%s: %s", tc.name, reply.Err.Data)
		}
		if !strings.Contains(said.Next, " up Demo --queue 1260") || strings.Contains(said.Hint, "That phone is yours") != tc.mine || strings.Contains(said.Next+said.Hint, " down") {
			t.Errorf("%s: next %q, hint %q", tc.name, said.Next, said.Hint)
		}
		if mine, known := said.Holders[0]["mine"]; known != (tc.session != "") || known && mine != tc.mine {
			t.Errorf("%s: %v", tc.name, said.Holders[0])
		}
	}
}

// `status` says whether an up would be let in now, and names a phone that has ended as the last one, never as the one that runs.
func TestStatusSaysWhetherTheMachineIsFree(t *testing.T) {
	for _, tc := range []struct {
		name, device string
		up, ended    []string
		free         bool
		holders      int
	}{
		{name: "nothing ever ran", free: true},
		{name: "the last one has ended", ended: []string{soloKey}, free: true},
		{name: "it runs", up: []string{soloKey}},
		{name: "another one has the machine", device: "d4", up: []string{soloKey}, holders: 1},
		{name: "another name is beside it", device: "d4", up: []string{"d1"}, free: true},
		{name: "one without a name needs them gone", up: []string{"d1", "d2"}, holders: 2},
		{name: "this name runs", device: "d1", up: []string{"d1"}},
		{name: "the kit's own work keeps nobody out", up: []string{bgDevice, lsDevice}, free: true},
	} {
		p := newPhones(append(slices.Clone(tc.up), tc.ended...)...)
		for _, key := range tc.ended {
			p.end(key)
		}
		h := &Status{Reads: Reads{Sessions: p.all, Judge: liveJudge}}
		key, state := tc.device, "none"
		if key == "" {
			key = soloKey
		}
		raw, found, _ := p.Get(t.Context(), key)
		if found {
			state = str(p.docs[key], "state")
		}
		read := key // the read gate names the device: "solo" is the one without a name
		if key == soloKey {
			read = ports.SoloDevice
		}
		body := h.withRoom(t.Context(), &service.Request{}, mustRaw(map[string]any{"ok": true, "state": state, "session": "run-" + key}), read, raw)
		var got struct {
			Free    *bool            `json:"free"`
			Session *string          `json:"session"`
			Last    map[string]any   `json:"last"`
			By      map[string]any   `json:"started_by"`
			Holders []map[string]any `json:"holders"`
		}
		if err := json.Unmarshal(body, &got); err != nil || got.Free == nil || *got.Free != tc.free || len(got.Holders) != tc.holders {
			t.Errorf("%s: %s", tc.name, body)
			continue
		}
		over := state == "ended"
		if over != (got.Session == nil) || over != (got.Last["session"] == "run-"+key) || (state == "ready") != (got.By["folder"] == "/home/me/shop") {
			t.Errorf("%s: %s", tc.name, body)
		}
	}
}

// An agent reads of its own phone what runs there, and that it is its own; not a second time in words why the place is taken.
func TestStatusOfOnesOwnPhone(t *testing.T) {
	for _, mine := range []bool{true, false} {
		p := newPhones("d1")
		h := &Status{Reads: Reads{Sessions: p.all, Judge: liveJudge}}
		c := &service.Request{Device: "d1"}
		c.Session = "s1"
		c.SetCustody(func(string, string) (role, ends string, own bool) {
			if mine {
				return "started", "session", true
			}
			return "", "", true
		}, nil, nil, nil)
		raw, _, _ := p.Get(t.Context(), "d1")
		var got map[string]any
		if err := json.Unmarshal(h.withRoom(t.Context(), c, []byte(`{"ok":true,"state":"ready"}`), "d1", raw), &got); err != nil {
			t.Fatal(err)
		}
		if _, why := got["why_busy"]; got["free"] != false || got["mine"] != mine || why == mine {
			t.Errorf("mine %v: %v", mine, got)
		}
	}
}

// liveJudge takes every session whose supervisor is process 1 for a live one.
func liveJudge() service.Judge {
	return service.Judge{Now: time.Now(), Runs: func(pid int, _ uint64) bool { return pid == 1 }}
}

// The folder a phone was started in is for callers of this machine: one through a context may be a guest who only looks.
func TestAFolderStaysOnItsMachine(t *testing.T) {
	doc := map[string]any{"started_by": map[string]any{"folder": "/home/me/shop"}}
	for origin, told := range map[wire.Origin]bool{"": true, wire.OriginCLI: true, wire.OriginExtension: true, wire.OriginMCP: true, wire.OriginCodeMode: true,
		wire.OriginServe: false, wire.OriginSSHForced: false, wire.OriginJournal: false, wire.OriginGated: false, "new": false} {
		by := startedBy(&service.Request{Caller: service.Caller{Origin: origin}}, "d1", doc)
		if _, said := by["folder"]; said != told || by["shell"] != true {
			t.Errorf("%q: %v", origin, by)
		}
	}
	if doc["started_by"].(map[string]any)["folder"] == nil { //nolint:forcetypeassert // made above
		t.Error("the record itself was changed")
	}
}
