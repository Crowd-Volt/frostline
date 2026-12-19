package lifecycleverbs

import (
	"context"
	"strings"
	"testing"

	"frostline/api/wire"
	"frostline/service"
	agentsession "frostline/session"
)

// SEC-3424 N-b: a fork's own up claims the device the fork claimed as the same launch: its claim carries the fork's claim's token
// (Caller.JoinClaim), which the store checks, so another launch of the device by the session meanwhile is refused (ErrLaunching).
func TestAForksUpJoinsTheForksClaim(t *testing.T) {
	t.Parallel()
	w := newForkWorld()
	tokens := map[string][]string{} // device → the token each claim of it carried in, in order
	claim := func(caller string, started *agentsession.Started) error {
		tokens[started.Name] = append(tokens[started.Name], started.Launch)
		err := w.claim(caller, started)
		if started.Launch == "" {
			started.Launch = "tok-" + started.Name // the store's answer: the claim's token
		}
		return err
	}
	h := w.handler(t)
	h.Up = func(ctx context.Context, c *service.Request) (service.Reply, error) {
		if _, f := c.ClaimStarted(string(c.Device), false); f != nil {
			t.Errorf("the fork's up's claim: %v", f)
		}
		return w.up(ctx, c)
	}
	var out statusOut
	c := memberCall(t, "fork", `{"name":"s1-f1","wait":0}`, "", &out, wire.OutputJSON)
	c.Device, c.Session, c.RunOwnerOnly = "a-s1", "s1", true
	c.SetCustody(w.holding, claim, w.launched, nil)
	if _, err := h.Handle(t.Context(), c); err != nil || jsonOut(t, &out)["ok"] != true {
		t.Fatalf("the fork: %v %s", err, out.String())
	}
	if got := tokens["s1-f1"]; len(got) != 2 || got[0] != "" || got[1] != "tok-s1-f1" {
		t.Errorf("the claims of s1-f1 carried %q, want the fork's none and its up's the fork's token", got)
	}
}

// SEC-3424 N-a: with owners that could not be read, a fork NAME and a relaunch are refused with the words of an unread store,
// never as another agent session's device.
func TestUnreadOwnersAreRefusedAsUnread(t *testing.T) {
	t.Parallel()
	none := func(context.Context) SessionOwners { return (*agentsession.Store)(nil).WithCurrent(nil) }
	f := &Fork{Owners: none}
	if why := f.unreachable(context.Background(), "dev-x"); !strings.Contains(why, "could not be read") || strings.Contains(why, "another agent session") {
		t.Errorf("a fork to dev-x with unread owners: %q", why)
	}
	box := restartBox(t, restartable)
	box.relaunch.Owners = none
	out, answer := relaunchedOn(t, box.relaunch, "d1")
	note, _ := answer["webgl_note"].(string)
	if len(box.steps) != 0 || !strings.Contains(note, "could not be read") {
		t.Errorf("a relaunch with unread owners: steps %v: %s", box.steps, out)
	}
}

// SEC-3424-delta2 F-B: a person's up of the fork's name that lands during the copy makes the lent up answer "already running"
// with nothing launched and its claim not settled: the fork undoes its claim and is refused, so the claim never marks that person's
// device as the fork's (REVIEW-2028b N3).
func TestAForkWhoseUpFindsTheNameRunningLeavesNoClaim(t *testing.T) {
	t.Parallel()
	w := newForkWorld()
	h := w.handler(t)
	h.Up = func(context.Context, *service.Request) (service.Reply, error) {
		w.setRecord("s1-f1", `{"state":"ready","id":"person-run"}`) // the person's up, which won the name
		return service.Reply{Result: []byte(`{"ok":true,"already":true,"device":"s1-f1"}`)}, nil
	}
	var out statusOut
	c := memberCall(t, "fork", `{"name":"s1-f1","wait":0}`, "", &out, wire.OutputJSON)
	c.Device, c.Session, c.RunOwnerOnly = "a-s1", "s1", true
	w.custody(c)
	if _, err := h.Handle(t.Context(), c); err != nil {
		t.Fatal(err)
	}
	if answer := jsonOut(t, &out); answer["ok"] == true || answer["error"] != "busy" {
		t.Errorf("a fork whose up found the name running answered %s, want refused busy", out.String())
	}
	if held := w.heldBy("s1-f1"); held != "" {
		t.Errorf("after the refusal s1-f1 is held by %q, want no claim", held)
	}
}
