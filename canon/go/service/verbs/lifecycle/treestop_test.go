package lifecycleverbs

import (
	"context"
	"errors"
	"strings"
	"testing"

	"frostline/domain/principal"
)

// the lab tree's records: the account core's solo record, whose run is one of the tree's (/tree/stack/runs) or not
const (
	treeLiveDoc  = `{"id":"s1","state":"ready","run":"/tree/stack/runs/s1","prefix":"/s/dn-aaaaaa/p","t_up":1000,"supervisor_pid":4242,"supervisor_t":1099.5}`
	treeEndedDoc = `{"id":"s1","state":"ended","ended":1050,"run":"/tree/stack/runs/s1","t_up":1000,"supervisor_pid":4242,"supervisor_t":1000}`
	installedDoc = `{"id":"s1","state":"ready","run":"/home/dev/.local/state/frostline/runs/s1","t_up":1000,"supervisor_pid":4242,"supervisor_t":1099.5}`
)

// The tree's stop is `down` of the solo device, on the session read: the stop asked (named the lab route's, with no refill and
// the wait), the supervisor waited for, the teardown and the record's end, as the developer who ran it.
func TestTheTreesStopIsDownOfTheSessionItRead(t *testing.T) {
	h := newDown(t, map[string]string{soloKey: treeLiveDoc})
	out := h.down().treeStop(t.Context(), principal.Principal{UID: 1000, PID: 77}, "/tree/stack/runs", "", 240)
	if out["ok"] != true || out["state"] != "ended" {
		t.Fatalf("stop: %v", out)
	}
	h.wantLog("begin", "ask", "merge:stop_by", "exit:4242", "finish", "merge:state,ended", "end")
	w := h.words[0]
	if w.Session != "s1" || w.Why != treeStopWhy || !w.NoRefill || !w.Wait || w.Timeout != 240 || w.Caller.PID != 77 || w.Caller.UID != 1000 {
		t.Fatalf("words %+v", w)
	}
	if tgt := h.stopper.targets[0]; tgt.Device != "" || !tgt.Solo {
		t.Fatalf("target %+v", tgt)
	}
	if h.state(soloKey) != "ended" {
		t.Fatalf("the record is %q", h.state(soloKey))
	}
}

// An ended session whose supervisor is gone is reaped, and nothing is asked of it.
func TestTheTreesEndedSessionIsReaped(t *testing.T) {
	h := newDown(t, map[string]string{soloKey: treeEndedDoc})
	h.end(4242) // its supervisor is gone
	if out := h.down().treeStop(t.Context(), principal.Principal{UID: 1000, PID: 77}, "/tree/stack/runs", "s1", 240); out["ok"] == false {
		t.Fatalf("stop: %v", out)
	}
	h.wantLog("begin", "reap", "end")
}

// What is not the tree's own session is never stopped: no record, another session than the one named, or a session whose run is
// not one of the tree's (an installed kit's, in the same store).
func TestWhatIsNotTheTreesSessionIsLeftAlone(t *testing.T) {
	for name, c := range map[string]struct{ doc, session string }{
		"no record":                    {},
		"another session than named":   {doc: treeLiveDoc, session: "s0"},
		"an installed kit's session":   {doc: installedDoc},
		"a run beside the tree's runs": {doc: `{"id":"s1","state":"ready","run":"/tree/stack/runs-old/s1","supervisor_pid":4242}`},
		"a run under a run":            {doc: `{"id":"s1","state":"ready","run":"/tree/stack/runs/s0/s1","supervisor_pid":4242}`},
		"a record with no id":          {doc: `{"state":"ready","run":"/tree/stack/runs","supervisor_pid":4242}`},
		"an id that is not a name":     {doc: `{"id":"a/../s1","state":"ready","run":"/tree/stack/runs/s1","supervisor_pid":4242}`},
		"an id that is a path":         {doc: `{"id":"a/s1","state":"ready","run":"/tree/stack/runs/a/s1","supervisor_pid":4242}`},
	} {
		t.Run(name, func(t *testing.T) {
			docs := map[string]string{}
			if c.doc != "" {
				docs[soloKey] = c.doc
			}
			h := newDown(t, docs)
			out := h.down().treeStop(t.Context(), principal.Principal{UID: 1000, PID: 77}, "/tree/stack/runs", c.session, 240)
			if out["ok"] != true || out["already"] != true || out["message"] != "nothing of this tree to stop" {
				t.Fatalf("stop: %v", out)
			}
			h.wantLog()
		})
	}
}

// A stop that fails answers the CLI's refusal object: ok false, its class, its words and fields.
func TestTheTreesFailedStopIsItsRefusal(t *testing.T) {
	h := newDown(t, map[string]string{soloKey: treeLiveDoc})
	h.exitGone = false
	out := h.down().treeStop(t.Context(), principal.Principal{UID: 1000, PID: 77}, "/tree/stack/runs", "", 1)
	if out["ok"] != false || out["error"] != "timeout" || out["teardown"] != "partial" || out["session"] != "s1" {
		t.Fatalf("stop: %v", out)
	}
	h2 := newDown(t, map[string]string{soloKey: treeLiveDoc})
	h2.stopper.err = map[string]error{"ask": errors.New("the stop file could not be written")}
	if out := h2.down().treeStop(t.Context(), principal.Principal{UID: 1000, PID: 77}, "/tree/stack/runs", "", 240); out["ok"] != false || out["error"] != "internal" {
		t.Fatalf("stop: %v", out)
	}
}

// swapping is the store of an installed kit's `up` that replaces the record right after the tree's stop read it.
type swapping struct {
	*downHarness
	reads int
}

func (s *swapping) Get(ctx context.Context, key string) ([]byte, bool, error) {
	s.reads++
	if s.reads == 2 {
		s.docs[key] = strings.Replace(installedDoc, `"s1"`, `"s2"`, 1)
	}
	return s.downHarness.Get(ctx, key)
}

// A record replaced between the tree's check and its stop is left alone, and no refusal is noted in that other session's run.
func TestTheTreesStopNotesNothingInASessionThatReplacedItsOwn(t *testing.T) {
	h := newDown(t, map[string]string{soloKey: treeLiveDoc})
	d := h.down()
	d.Sessions = &swapping{downHarness: h}
	out := d.treeStop(t.Context(), principal.Principal{UID: 1000, PID: 77}, "/tree/stack/runs", "", 240)
	if out["ok"] != true || out["already"] != true || out["current"] != "s2" {
		t.Fatalf("stop: %v", out)
	}
	h.wantLog("begin", "end")
}
