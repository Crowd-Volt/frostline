package agentdevice

import (
	"context"
	"encoding/json"
	"strconv"
	"strings"
	"testing"

	"frostline/domain/observe"
)

// commandAs runs a command in the named client session.
func (r *rig) commandAs(t *testing.T, sess, command string, positionals []string) rpcAnswer {
	t.Helper()
	return r.method(t, "agent_device.command", map[string]any{"session": sess, "command": command, "positionals": positionals,
		"meta": map[string]any{"requestId": "r1"}, "token": testSecret}, nil)
}

// typedSince is the last type call after mark, its stdin, and whether any call after mark carries text in its arguments.
func (r *rig) typedSince(t *testing.T, mark int, text string) (call, stdin string) {
	t.Helper()
	calls, stdins := r.core.Calls()[mark:], r.core.Stdins()[mark:]
	for i, c := range calls {
		if strings.Contains(c, text) {
			t.Fatalf("%q reached the core in an argument: %s", text, c)
		}
		if strings.HasPrefix(c, "type ") {
			call, stdin = c, stdins[i]
		}
	}
	return call, stdin
}

func sentAsSecret(t *testing.T, what, call, stdin, text string) {
	t.Helper()
	if !strings.Contains(call, `"secret":true`) || stdin != text+"\n" {
		t.Fatalf("%s: typed %s with stdin %q, want a secret", what, call, stdin)
	}
}

// SEC-REV-2528-delta D1: text goes as plain only into a field the session's own frame shows is plain. A target the
// adapter cannot place reads the screen, and any secure field on it makes the text a secret.
func TestSecretWhenTheSessionCannotPlaceTheTarget(t *testing.T) {
	t.Run("coordinates with no frame", func(t *testing.T) { // P1: a screenshot-plus-coordinates client
		r := newRig(t, nil)
		r.command(t, "open", []string{"hello"}, nil)
		mark := len(r.core.Calls())
		if a := r.command(t, "fill", []string{"196", "560", "PROBEPW2"}, nil); a.Error != nil {
			t.Fatalf("fill: %+v", a.Error)
		}
		call, stdin := r.typedSince(t, mark, "PROBEPW2")
		sentAsSecret(t, "fill by coordinates without a snapshot", call, stdin, "PROBEPW2")
	})
	t.Run("pinned ref from another session", func(t *testing.T) { // P2
		r := newRig(t, nil)
		snap := r.commandAs(t, "a", "snapshot", nil)
		gen := strconv.FormatUint(uint64(num(snap.Result.Data["refsGeneration"])), 10)
		mark := len(r.core.Calls())
		if a := r.commandAs(t, "b", "fill", []string{"@e4-s" + gen, "PROBEPW1"}); a.Error != nil {
			t.Fatalf("fill: %+v", a.Error)
		}
		call, stdin := r.typedSince(t, mark, "PROBEPW1")
		sentAsSecret(t, "a pinned ref this session never read", call, stdin, "PROBEPW1")
	})
	t.Run("pinned ref into a newer frame", func(t *testing.T) {
		// The session's own frame has a plain e3 (Email); the newer frame's e3 is a secure field.
		r := newRig(t, nil)
		r.command(t, "snapshot", nil, nil)
		r.commandAs(t, "other", "snapshot", nil)
		r.commandAs(t, "other", "press", []string{"@e2"}) // Continue: the welcome screen
		r.commandAs(t, "other", "snapshot", nil)
		r.commandAs(t, "other", "press", []string{"@e2"}) // Back: the sign-in screen
		snap := r.commandAs(t, "other", "snapshot", nil)
		if nodes := list(snap.Result.Data["nodes"]); len(nodes) != 3 || at(nodes[2], "password") != true {
			t.Fatalf("sign-in screen: %v", nodes)
		}
		gen := strconv.FormatUint(uint64(num(snap.Result.Data["refsGeneration"])), 10)
		mark := len(r.core.Calls())
		if a := r.command(t, "fill", []string{"@e3-s" + gen, "PROBEPIN"}, nil); a.Error != nil {
			t.Fatalf("fill: %+v", a.Error)
		}
		call, stdin := r.typedSince(t, mark, "PROBEPIN")
		sentAsSecret(t, "a pinned ref into a frame the session does not hold", call, stdin, "PROBEPIN")
	})
	t.Run("focus moved without a tap", func(t *testing.T) { // P3: a keyboard's Next key, a field focused on appear
		r := newRig(t, nil)
		r.command(t, "open", []string{"hello"}, nil)
		mark := len(r.core.Calls())
		if a := r.command(t, "type", []string{"PROBEPW4"}, nil); a.Error != nil {
			t.Fatalf("type after open: %+v", a.Error)
		}
		call, stdin := r.typedSince(t, mark, "PROBEPW4")
		sentAsSecret(t, "type with no tap on a screen with a secure field", call, stdin, "PROBEPW4")
		r.command(t, "snapshot", nil, nil)
		r.command(t, "press", []string{"@e3"}, nil) // Email
		mark = len(r.core.Calls())
		r.command(t, "type", []string{"me@example.com\n"}, nil)
		if calls := r.core.Calls()[mark:]; len(calls) != 2 || calls[0] != `type {"text":"me@example.com"}` || calls[1] != `type {"text":"\n"}` {
			t.Fatalf("type into the tapped plain field: %v", calls)
		}
		mark = len(r.core.Calls())
		r.command(t, "type", []string{"PROBEPW3"}, nil)
		call, stdin = r.typedSince(t, mark, "PROBEPW3")
		sentAsSecret(t, "type after a line break moved focus", call, stdin, "PROBEPW3")
	})
	t.Run("plain where the session can place it", func(t *testing.T) {
		r := newRig(t, nil)
		r.command(t, "snapshot", nil, nil)
		mark := len(r.core.Calls())
		r.command(t, "fill", []string{"@e3", "José"}, nil) // a key no US keyboard has: plain text only
		if calls := r.core.Calls()[mark:]; calls[len(calls)-1] != `type {"clear":true,"text":"José"}` {
			t.Fatalf("fill into a plain field of the session's frame: %v", calls)
		}
		r.command(t, "press", []string{"@e2"}, nil) // the welcome screen: no field is secure
		mark = len(r.core.Calls())
		r.command(t, "fill", []string{"196", "200", "Zoë"}, nil)
		if calls := r.core.Calls()[mark:]; calls[len(calls)-1] != `type {"clear":true,"text":"Zoë"}` ||
			calls[len(calls)-2] != `look {"only":"fields"}` {
			t.Fatalf("fill by coordinates on a screen with no secure field: %v", calls)
		}
	})
}

// SEC-REV-2528-delta D4: scroll, back, open and a tap on what is not a field leave the focus unknown, so the next type
// reads the screen again.
func TestScrollBackAndOpenEndTheFocus(t *testing.T) {
	for _, step := range []struct {
		command     string
		positionals []string
	}{{"scroll", []string{"down"}}, {"back", nil}, {"open", []string{"hello"}}, {"press", []string{"@e1"}}} { // e1: a label, not a field
		r := newRig(t, nil)
		r.command(t, "open", []string{"hello"}, nil)
		r.command(t, "snapshot", nil, nil)
		r.command(t, "fill", []string{"@e4", "pw"}, nil) // focus: the secure field
		r.command(t, step.command, step.positionals, nil)
		mark := len(r.core.Calls())
		r.command(t, "type", []string{"pw2"}, nil)
		if calls := r.core.Calls()[mark:]; len(calls) != 2 || calls[0] != `look {"only":"fields"}` || calls[1] != `type {"secret":true}` {
			t.Fatalf("type after %s: %v", step.command, calls)
		}
	}
}

// frameCore serves one look frame, refuses the first tap as stale with another frame, and takes the retry.
type frameCore struct {
	seen, now []observe.Node
	taps      []string
	gen       uint64
}

func (f *frameCore) rows(screen []observe.Node) []observe.PublicRow {
	f.gen++
	rows, err := observe.BuildRefRows(screen, observe.LabelOptions{Width: 393, Height: 852}, "all", f.gen)
	if err != nil {
		panic(err)
	}
	return observe.ProjectRefRows(rows)
}

func (f *frameCore) Call(_ context.Context, verb string, args json.RawMessage, _ []byte) (Reply, error) {
	switch verb {
	case "look":
		return reply(map[string]any{"ok": true, "rows": f.rows(f.seen), "gen": f.gen, "w": 393, "h": 852}), nil
	case "tap":
		f.taps = append(f.taps, string(args))
		if len(f.taps) > 1 {
			return reply(map[string]any{"ok": true}), nil
		}
		b, _ := json.Marshal(map[string]any{"ok": false, "cmd": "tap", "error": "stale-ref", "message": "older screen generation",
			"gen": f.gen + 1, "rows": f.rows(f.now)})
		return Reply{JSON: b, Code: 1}, nil
	}
	return refusedReply("usage", "unexpected "+verb), nil
}

// SEC-REV-2528-delta D3: a bare ref is tapped again in the stale tap's frame only when that frame shows the same row at the
// same place.
func TestBareRefRetryNeedsTheSameRow(t *testing.T) {
	at := func(x, y float64) []float64 { return []float64{x, y} }
	screen := func(label string, y float64) []observe.Node {
		return []observe.Node{{ID: 1, Class: "UILabel", Label: "Hello", Center: at(196, 200)},
			{ID: 2, Class: "UIButton", Button: true, Label: label, Center: at(196, y)}}
	}
	for _, c := range []struct {
		name  string
		now   []observe.Node
		retry bool
	}{
		{"same row, same place", screen("Continue", 400), true},
		{"same label elsewhere", screen("Continue", 600), false},
		{"another label at the same place", screen("Delete", 400), false},
	} {
		core := &frameCore{seen: screen("Continue", 400), now: c.now}
		a := NewAdapter(core, "d1", nil, nil)
		ctx := t.Context()
		if _, err := a.command(ctx, &commandParams{Session: "s", Command: "snapshot"}, ""); err != nil {
			t.Fatalf("%s: snapshot: %v", c.name, err)
		}
		_, err := a.command(ctx, &commandParams{Session: "s", Command: "press", Positionals: []string{"@e2"}}, "")
		if retried := len(core.taps) == 2; retried != c.retry || (err == nil) != c.retry {
			t.Fatalf("%s: taps %v, err %v; want retry %v", c.name, core.taps, err, c.retry)
		}
	}
}

// SEC-2528-delta2 N1/N2: focus is unknown while an input is out. A tap, type, open or relaunch that fails may still have
// landed (the core answers some failures after the touch went in, and a client can give up on a call already sent), so
// the next type reads the screen instead of trusting the focus from before it.
func TestAFailedInputLeavesTheFocusUnknown(t *testing.T) {
	for _, c := range []struct {
		flags               map[string]any
		name, fail, command string
		positionals         []string
	}{
		{nil, "press", "tap", "press", []string{"196", "560"}},
		{nil, "fill's tap", "tap", "fill", []string{"@e3", "x"}},
		{nil, "type", "type", "type", []string{"me@example.com\n"}},
		{map[string]any{"relaunch": true}, "open --relaunch", "relaunch", "open", []string{"hello"}},
	} {
		t.Run(c.name, func(t *testing.T) {
			r := newRig(t, nil)
			r.command(t, "open", []string{"hello"}, nil)
			r.command(t, "snapshot", nil, nil)
			r.command(t, "press", []string{"@e3"}, nil) // Email: the focus is plain
			r.core.failOnce(c.fail)
			if a := r.command(t, c.command, c.positionals, c.flags); a.Error == nil {
				t.Fatalf("%s did not fail", c.name)
			}
			mark := len(r.core.Calls())
			r.command(t, "type", []string{"PROBEQ1"}, nil)
			call, stdin := r.typedSince(t, mark, "PROBEQ1")
			sentAsSecret(t, "type after a failed "+c.name, call, stdin, "PROBEQ1")
		})
	}
}

// SEC-2528-delta2 N3/N5/N6: a line break or tab can move focus to the next field, often the password field, so what follows
// it is decided again from the screen; the break itself goes as plain text, which holds nothing secret.
func TestWhatFollowsABreakIsDecidedAgain(t *testing.T) {
	for _, c := range []struct{ name, command, text string }{
		{"fill with a line break", "fill", "me@example.com\nPROBEQ3"},
		{"type with a tab", "type", "me@example.com\tPROBEQ3"},
		{"type with a CRLF", "type", "me@example.com\r\nPROBEQ3"},
	} {
		t.Run(c.name, func(t *testing.T) {
			r := newRig(t, nil)
			r.command(t, "snapshot", nil, nil)
			r.command(t, "press", []string{"@e3"}, nil) // Email: the focus is plain
			positionals := []string{c.text}
			if c.command == "fill" {
				positionals = []string{"@e3", c.text}
			}
			mark := len(r.core.Calls())
			if a := r.command(t, c.command, positionals, nil); a.Error != nil {
				t.Fatalf("%s: %+v", c.name, a.Error)
			}
			call, stdin := r.typedSince(t, mark, "PROBEQ3")
			sentAsSecret(t, c.name, call, stdin, "PROBEQ3")
			if calls := r.core.Calls()[mark:]; !strings.Contains(strings.Join(calls, ";"), `"text":"me@example.com"`) {
				t.Fatalf("%s: the plain part before the break: %v", c.name, calls)
			}
		})
	}
	t.Run("a bare return after a tap by coordinates", func(t *testing.T) { // N6: a vision agent submits the form
		r := newRig(t, nil)
		r.command(t, "press", []string{"196", "560"}, nil)
		mark := len(r.core.Calls())
		if a := r.command(t, "type", []string{"\n"}, nil); a.Error != nil {
			t.Fatalf("type return: %+v", a.Error)
		}
		if calls := r.core.Calls()[mark:]; len(calls) != 1 || calls[0] != `type {"text":"\n"}` {
			t.Fatalf("type return: %v", calls)
		}
	})
}
