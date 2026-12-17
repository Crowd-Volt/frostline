package main

import (
	"context"
	"encoding/json"
	"slices"
	"strconv"
	"strings"
	"sync"
	"testing"
	"time"

	"frostline/api/wire"
	"frostline/schema"
	"frostline/service"
)

// root 12-17, from canvas-ui's take-over recording: while a person drove, the search field read "EmperorEmperor penguin",
// the person's text and the agent's typed into it at once. A person's hold must stop that: with the device held, the person's
// and the agent's `type` calls arrive interleaved, and only the person's text reaches the device; the agent's calls are
// refused with person-driving before the verb runs. Once the person gives the device back, the agent's text lands again. Each
// row the live feed sends says who made the call (by), so the page can show the person's own typing as theirs, and the agent's
// held calls come as held rows (status held), so it can show that the agent tried and waits.
func TestUnderAPersonsHoldOnlyThePersonsTypingLands(t *testing.T) {
	var mu sync.Mutex
	var landed []string
	var rows <-chan []byte
	g := newGateBox(t, func(cfg *service.Config) {
		watched, stop := cfg.CallLog.Watch(deviceOfC)
		t.Cleanup(stop)
		rows = watched
		verbs := cfg.Natives.Verbs()
		for i := range verbs {
			if verbs[i].Name != "type" {
				continue
			}
			verbs[i].Handle = func(_ context.Context, c *service.Request) (service.Reply, error) {
				args, _ := service.TypedArguments(c.Args).(*schema.TypeArgs)
				if args == nil || args.Text == nil {
					t.Error("a type call reached the device with no text")
					return service.Reply{}, nil
				}
				mu.Lock()
				landed = append(landed, *args.Text)
				mu.Unlock()
				return service.Reply{}, nil
			}
		}
		natives, err := service.NewNatives(verbs...)
		if err != nil {
			t.Fatal(err)
		}
		cfg.Natives = natives
	})
	agentBook(t, g)
	typed := func(agent bool, text string) reply {
		args := `{"text":` + strconv.Quote(text) + `}`
		c := call("type", deviceOfC, args, nil)
		if agent {
			c = agentCall("type", deviceOfC, args, sessionC, wire.OriginCodeMode)
		}
		return g.send(t, "type", &c)
	}
	hold := call("device hold", deviceOfC, `{}`, nil)
	if r := g.send(t, "device hold", &hold); r.exit == nil || r.exit.Code != 0 {
		t.Fatalf("the person's hold: exit %+v out %q", r.exit, r.out+r.errText)
	}
	for _, step := range []struct {
		text  string
		agent bool
	}{{"Emperor", false}, {"Emperor", true}, {" penguin", true}, {" penguin", false}, {"!", true}} {
		r := typed(step.agent, step.text)
		said := r.out + r.errText
		if step.agent && !strings.Contains(said, service.PersonDriving) {
			t.Errorf("the agent's type %q under the hold was not refused with %s: exit %+v out %q", step.text, service.PersonDriving, r.exit, said)
		}
		if !step.agent && strings.Contains(said, service.PersonDriving) {
			t.Errorf("the person's own type %q was refused: %q", step.text, said)
		}
	}
	mu.Lock()
	got := strings.Join(landed, "")
	mu.Unlock()
	if got != "Emperor penguin" {
		t.Fatalf("the field under the hold reads %q, want only the person's %q", got, "Emperor penguin")
	}
	release := call("device release", deviceOfC, `{}`, nil)
	if r := g.send(t, "device release", &release); r.exit == nil || r.exit.Code != 0 {
		t.Fatalf("the person's give-back: exit %+v out %q", r.exit, r.out+r.errText)
	}
	if r := typed(true, " colony"); strings.Contains(r.out+r.errText, service.PersonDriving) {
		t.Fatalf("the agent's type after the give-back was refused: %q", r.out+r.errText)
	}
	mu.Lock()
	if !slices.Equal(landed, []string{"Emperor", " penguin", " colony"}) {
		t.Fatalf("typed in order: %q", landed)
	}
	mu.Unlock()
	var by []string
	for len(by) < 8 {
		select {
		case line := <-rows:
			var row struct {
				By     string   `json:"by"`
				Status string   `json:"status"`
				Argv   []string `json:"argv"`
			}
			if err := json.Unmarshal(line, &row); err != nil {
				t.Fatalf("a fed row: %v: %s", err, line)
			}
			by = append(by, strings.TrimSpace(row.Argv[0]+" "+row.By+" "+row.Status))
		case <-time.After(5 * time.Second):
			t.Fatalf("the feed sent %q, want 8 rows", by)
		}
	}
	want := []string{"device person", "type person", "type agent held", "type agent held", "type person", "type agent held",
		"device person", "type agent"}
	if !slices.Equal(by, want) {
		t.Fatalf("who made each fed row: %q, want %q", by, want)
	}
}
