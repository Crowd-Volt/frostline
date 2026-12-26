//go:build linux

package run

import (
	"context"
	"strings"
	"testing"

	"frostline/codemode/runjson"
)

const busyMessage = "A solo session of Preferences (started 21:23, 2 min ago, ends by 21:46) is using the whole box; devices can " +
	"start once it ends. Wait for it, or run `frostline down` and try again."

// busyUp is an agent's d.up on its device while the box is held, with reply message as the core's.
func busyUp(t *testing.T, message string) runjson.Object {
	t.Helper()
	caller := &fakeCaller{reply: func([]string) jsonValue {
		return runjson.Object{"ok": false, "error": "busy", "message": message, "next": "frostline down", "cmd": "up"}
	}}
	b, err := NewBroker(&BrokerOptions{Caller: caller, RunID: "r-busy", Device: "a-sessa"})
	if err != nil {
		t.Fatal(err)
	}
	req, err := runjson.Decode([]byte(`{"op": "device", "args": {"path": "up", "options": {"app": "settings"}}}`))
	if err != nil {
		t.Fatal(err)
	}
	return b.HandleValue(context.Background(), req)
}

// First-hour dogfood (12-14): an agent's d.up while the box was held said only "up failed (busy)"; the CLI said who held it
// and the command that frees it. The core's words reach the script.
func TestAnAgentsBusyUpSaysWhoHoldsTheBox(t *testing.T) {
	got := busyUp(t, busyMessage)
	if got["ok"] != false || got["error"] != "busy" || got["message"] != busyMessage || got["next"] != "frostline down" {
		t.Fatalf("busy up %v", got)
	}
}

func TestABusyUpShowsNoPathOrUnprintableWords(t *testing.T) {
	for _, message := range []string{"/var/lib/frostline/x holds it", "a\x1b[31mb", strings.Repeat("x", 401)} {
		if got := busyUp(t, message); got["message"] != "up failed (busy)" {
			t.Errorf("%.20q: message %v", message, got["message"])
		}
	}
}

// Since the refusal says who started the phone, and from which folder, it had a path in it, and a script read "up failed (busy)" alone (four
// of fifty agents, 12-25, looked it up with more calls). A script reads who holds the machine, and still no path.
func TestABusyUpSaysWhoHoldsTheMachineWithoutTheFolder(t *testing.T) {
	ask := func(message string, holders []any) runjson.Object {
		caller := &fakeCaller{reply: func([]string) jsonValue {
			return runjson.Object{"ok": false, "error": "busy", "message": message, "holders": holders, "cmd": "up",
				"next": "frostline --device a-sessa up settings --queue 1440", "hint": "it waits in line and starts by itself"}
		}}
		b, err := NewBroker(&BrokerOptions{Caller: caller, RunID: "r-busy", Device: "a-sessa"})
		if err != nil {
			t.Fatal(err)
		}
		req, err := runjson.Decode([]byte(`{"op": "device", "args": {"path": "up", "options": {"app": "settings"}}}`))
		if err != nil {
			t.Fatal(err)
		}
		return b.HandleValue(context.Background(), req)
	}
	held := []any{
		runjson.Object{"app": "Settings", "started_by": runjson.Object{"folder": "/home/me/my shop, (new)"}},
		runjson.Object{"app": "Maps", "started_by": runjson.Object{"agent": "claude-code", "project": "fern", "folder": "/home/me/fern"}},
		runjson.Object{"app": "Clock"},
	}
	const from = "Settings (started 21:23 from a shell in /home/me/my shop, (new), ends by 21:46) runs without a device name"
	got := ask(from, held)
	if got["message"] != "Settings (started 21:23 from a shell, ends by 21:46) runs without a device name" ||
		got["next"] != "frostline --device a-sessa up settings --queue 1440" || got["hint"] != "it waits in line and starts by itself" {
		t.Fatalf("busy up %v", got)
	}
	if got = ask("2 phones run: Maps on a (by claude-code in fern); Settings on b (from a shell in /home/me/my shop, (new))", held); got["message"] !=
		"2 phones run: Maps on a (by claude-code in fern); Settings on b (from a shell)" {
		t.Fatalf("a project's name is no path: %v", got)
	}
	nested := []any{
		runjson.Object{"app": "Maps", "started_by": runjson.Object{"folder": "/home/me"}},
		runjson.Object{"app": "Settings", "started_by": runjson.Object{"folder": "/home/me/shop"}},
	}
	if got = ask("2 phones run: Maps on a (from a shell in /home/me); Settings on b (from a shell in /home/me/shop)", nested); got["message"] !=
		"2 phones run: Maps on a (from a shell); Settings on b (from a shell)" {
		t.Fatalf("one folder is the beginning of the other: %v", got)
	}
	odd := []any{
		runjson.Object{"app": "Maps", "started_by": runjson.Object{"agent": "claude-code", "project": "shops/fern"}},
		runjson.Object{"app": "Settings", "started_by": runjson.Object{"folder": "/home/me/\x1b[31mred\x07"}},
	}
	if got = ask("2 phones run: Maps on a (by claude-code in shops/fern); Settings on b (from a shell in /home/me/red)", odd); got["message"] !=
		"2 phones run: Maps on a (by claude-code); Settings on b (from a shell)" {
		t.Fatalf("a project that is a path, and a folder with control characters: %v", got)
	}
	for _, message := range []string{from + "; see /var/log/x", "held from a shell in /home/you/other"} {
		if got = ask(message, held); got["message"] != "up failed (busy)" {
			t.Errorf("%q: %v", message, got["message"])
		}
	}
}

// A swipe that names its direction takes nothing else of the finger's way, whichever door it comes through, and its fingers reach the command.
func TestASwipeTowardASideTakesNoPoints(t *testing.T) {
	for options, want := range map[string]string{
		`{"toward": "up"}`: "swipe --toward up", `{"toward": "left", "fingers": 3}`: "swipe --toward left --fingers 3",
		`{"toward": "sideways"}`: "", `{"toward": "up", "x1": 3}`: "", `{"toward": "up", "ms": 100}`: "", `{"toward": "up", "y2": 3}`: "", `{"toward": "up", "curve": "pan"}`: "", `{"toward": "up", "fingers": 5}`: "", `{"toward": 1}`: "",
	} {
		for _, envelope := range []string{`{"op": "device", "args": {"path": "swipe", "options": ` + options + `}}`, `{"op": "swipe", "args": ` + options + `}`} {
			var ran []string
			caller := &fakeCaller{reply: func(argv []string) jsonValue {
				ran = append(ran, strings.Join(argv, " "))
				return runjson.Object{"ok": true}
			}}
			b, err := NewBroker(&BrokerOptions{Caller: caller, RunID: "r-swipe", Device: "a-sessa"})
			if err != nil {
				t.Fatal(err)
			}
			req, err := runjson.Decode([]byte(envelope))
			if err != nil {
				t.Fatal(err)
			}
			got := b.HandleValue(t.Context(), req)
			if want == "" && (len(ran) != 0 || got["ok"] != false) || want != "" && (len(ran) != 1 || !strings.HasSuffix(ran[0], want)) {
				t.Errorf("%s: ran %q, %v", envelope, ran, got)
			}
		}
	}
}
