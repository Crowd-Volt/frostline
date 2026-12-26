package main

import (
	"context"
	"encoding/json"
	"fmt"
	"io"
	"os"
	"slices"
	"strings"
	"testing"

	"frostline/api/wire"
	"frostline/cli/callerio"
	"frostline/cli/local"
	"frostline/cli/remote"
)

// versionRemote answers `version` the way the box's core does.
type versionRemote struct {
	reply string
	fakeRemote
}

func (v *versionRemote) Call(_ context.Context, call *wire.Call, _ *callerio.Transfer, streams local.Streams, _ <-chan os.Signal, _ local.ArtifactSink) (wire.Exit, error) {
	v.got.n++
	v.got.call = *call
	_, _ = io.WriteString(streams.Stdout, v.reply)
	return v.exit, v.err
}

const boxVersion = `{"ok":true,"cmd":"version","release":"canon 4.38.5","version":"4.38.5","format":"4.12.0","kit_content":"2e30dcf97a79","recipe":"abc"}`

// alpha-4.38.5 laptop replay: `version` read /opt/frostline/stack/KIT-VERSION.json, which a laptop does not have.
func TestVersionThroughAContextShowsThisFrontAndTheBox(t *testing.T) {
	for _, argv := range [][]string{{"version"}, {"--version"}} {
		r := newRig(t, "")
		r.save(t, "one", "d1")
		box := &versionRemote{fakeRemote: fakeRemote{got: r.got}, reply: boxVersion}
		r.app.dial = func(remote.Resolved) (remoteCaller, error) { return box, nil }
		if code := r.run(t, argv...); code != 0 {
			t.Fatalf("%v: %d %s", argv, code, r.stderr)
		}
		want := "frostline 4.38.5 (box one, kit 2e30dcf97a79) · source and licences: frostline version --licence\nthis machine: client 0000000 · connected\n"
		if r.stdout.String() != want {
			t.Errorf("%v:\n%s\nwant:\n%s", argv, r.stdout, want)
		}
		if r.got.n != 1 || r.got.call.Verb != "version" || string(r.got.call.Args) != "{}" || r.got.call.Cwd != "/" || *r.local != 0 {
			t.Errorf("%v: sent %+v (%d local)", argv, r.got.call, *r.local)
		}
		for _, asked := range [][]string{{"version", "--json"}, {"version", "--licence", "--json"}} {
			if code := r.run(t, asked...); code != 0 || !strings.Contains(r.stdout.String(), `"front":{"target":"linux-arm64"`) || !strings.Contains(r.stdout.String(), `"box":{"ok":true,"cmd":"version","release":"canon 4.38.5"`) {
				t.Errorf("%v: %d %s %s", asked, code, r.stdout, r.stderr)
			}
		}
		if code := r.run(t, "version", "--licence"); code != 0 || !strings.Contains(r.stdout.String(), "this kit carries no source offer") || strings.Contains(r.stdout.String(), "client") {
			t.Errorf("--licence: %d %s %s", code, r.stdout, r.stderr)
		}
		if code := r.run(t, "version", "--license"); code != 2 || !strings.Contains(r.stderr.String(), "--licence") {
			t.Errorf("--license: %d %s %s", code, r.stdout, r.stderr)
		}
	}
}

// A box that does not answer fails the command, after this machine's half, which names the box.
func TestVersionThroughAContextKeepsThisFrontWhenTheBoxFails(t *testing.T) {
	r := newRig(t, "")
	r.save(t, "one", "")
	box := &versionRemote{fakeRemote: fakeRemote{got: r.got, err: os.ErrDeadlineExceeded}}
	r.app.dial = func(remote.Resolved) (remoteCaller, error) { return box, nil }
	if code := r.run(t, "version"); code == 0 || r.stdout.String() != "this machine: client 0000000 · box one did not answer\n" {
		t.Fatalf("%d: %s %s", code, r.stdout, r.stderr)
	}
	box.err, box.reply = nil, "not json"
	if code := r.run(t, "version"); code == 0 || !strings.Contains(r.stderr.String(), "unreadable") {
		t.Fatalf("%d: %s %s", code, r.stdout, r.stderr)
	}
}

// The laptop's help is the laptop's verb set: its own verbs, and exactly the verbs a context carries.
func TestHelpThroughAContextListsWhatRunsFromTheLaptop(t *testing.T) {
	for _, argv := range [][]string{{"help"}, {}, {"--help"}, {"-h"}, {"help", "--all"}} {
		r := newRig(t, "")
		r.save(t, "one", "")
		if code := r.run(t, argv...); code != 0 {
			t.Fatalf("%v: %d %s", argv, code, r.stderr)
		}
		words := strings.Fields(r.stdout.String())
		want := []string{"login", "context", "update", "forward", "rn", "mcp", "version", "up", "down", "look", "tap", "doctor"}
		if slices.Contains(argv, "--all") { // the short page has the newcomer's commands; --all has every one
			want = append(want, "device", "app", "state")
		}
		for _, verb := range want {
			if !slices.Contains(words, verb) {
				t.Errorf("%v: help does not list %s:\n%s", argv, verb, r.stdout)
			}
		}
		for _, verb := range []string{"serve", "team", "setup", "gc", "_enroll"} {
			if slices.Contains(words, verb) {
				t.Errorf("%v: help lists %s, which a context does not carry", argv, verb)
			}
		}
		if !strings.Contains(r.stdout.String(), "ssh YOU@box.example frostline COMMAND") || r.got.n != 0 || *r.local != 0 {
			t.Errorf("%v: %d remote, %d local:\n%s", argv, r.got.n, *r.local, r.stdout)
		}
	}
}

// Every verb the list names runs through the context: none of them is refused.
func TestEveryListedVerbIsOneAContextCarries(t *testing.T) {
	r := newRig(t, "")
	r.save(t, "one", "")
	if code := r.run(t, "help", "--json"); code != 0 {
		t.Fatalf("%d %s", code, r.stderr)
	}
	for _, verb := range []string{"device list", "state clear", "app add", "up", "wait"} {
		if !strings.Contains(r.stdout.String(), `"`+strings.Fields(verb)[0]+`"`) {
			t.Errorf("no %s in %s", verb, r.stdout)
		}
		if refusal := remoteRefusal(strings.Fields(verb)[0], verb); refusal != "" {
			t.Errorf("%s: %s", verb, refusal)
		}
	}
}

func TestHelpForAVerbAndForWhatIsBoxOnly(t *testing.T) {
	r := newRig(t, "")
	r.save(t, "one", "")
	for want, argv := range map[string][]string{
		"Usage\n  frostline tap":       {"help", "tap"},
		"Usage\n  frostline device":    {"help", "device"},
		"Usage\n  frostline doctor":    {"help", "doctor"},
		"Usage\n  frostline net":       {"help", "net"},
		"Usage\n  frostline login":     {"help", "login"},
		"sudo frostline team add NAME": {"help", "team"},
	} {
		if code := r.run(t, argv...); code != 0 || !strings.Contains(r.stdout.String(), want) {
			t.Errorf("%v: %d %s %s", argv, code, r.stdout, r.stderr)
		}
	}
	for want, argv := range map[string][]string{
		"topic pages are text in the box's kit": {"help", "media"},
	} {
		if code := r.run(t, argv...); code != 2 || !strings.Contains(strings.ToLower(r.stderr.String()), want) || !strings.Contains(r.stderr.String(), "  Hint:  run it in a shell on box.example\n") {
			t.Errorf("%v: %d %s %s", argv, code, r.stdout, r.stderr)
		}
	}
	if code := r.run(t, "help", "my topic"); code != 2 || !strings.Contains(r.stderr.String(), "  Hint:  run it in a shell on box.example\n") {
		t.Errorf("a topic of two words: %d %s", code, r.stderr)
	}
	if r.got.n != 0 || *r.local != 0 {
		t.Fatalf("help ran something: %d remote, %d local", r.got.n, *r.local)
	}
}

// ps goes to the box, which lists the caller's own devices (frostline_users.read_denial).
func TestDeviceListRunsThroughAContext(t *testing.T) {
	r := newRig(t, "")
	r.save(t, "one", "d1")
	if code := r.run(t, "device", "list"); code != 0 || r.got.n != 1 || r.got.call.Verb != "device list" || *r.local != 0 {
		t.Fatalf("%d, sent %+v: %s", code, r.got.call, r.stderr)
	}
}

// Without a context help is the box's own: the front renders the box's page and nothing is sent anywhere.
func TestHelpWithoutAContextStaysLocal(t *testing.T) {
	r := newRig(t, "")
	if code := r.run(t, "help"); code != 0 || r.got.n != 0 || !strings.Contains(r.stdout.String(), "Start here\n  up ") ||
		strings.Contains(r.stdout.String(), "On this machine") {
		t.Fatalf("%d, %d sent: %s", code, r.got.n, r.stdout)
	}
}

// version judges its words against its own grammar: an option it does not have is a usage error (exit 2, the class usage), on the
// box itself and through a context, and its own options still answer (the contract suite's wrong-unknown-flag case).
func TestVersionRefusesAnOptionItDoesNotHave(t *testing.T) {
	for _, context := range []bool{false, true} {
		r := newRig(t, "")
		if context {
			r.save(t, "one", "d1")
			box := &versionRemote{fakeRemote: fakeRemote{got: r.got}, reply: boxVersion}
			r.app.dial = func(remote.Resolved) (remoteCaller, error) { return box, nil }
		}
		code := r.run(t, "version", "--no-such-option-fl", "--json")
		if code != 2 || !strings.Contains(r.stdout.String(), `"error": "usage"`) && !strings.Contains(r.stdout.String(), `"error":"usage"`) || strings.Contains(r.stdout.String(), `"ok": true`) {
			t.Errorf("context %v: unknown option answered %d %s %s", context, code, r.stdout, r.stderr)
		}
		if context && r.got.n != 0 {
			t.Errorf("a refused version still asked the box")
		}
		r = newRig(t, "")
		if context {
			r.save(t, "one", "d1")
			box := &versionRemote{fakeRemote: fakeRemote{got: r.got}, reply: boxVersion}
			r.app.dial = func(remote.Resolved) (remoteCaller, error) { return box, nil }
		}
		if code := r.run(t, "version", "--deadline", "9", "--json"); context && code != 0 {
			t.Errorf("context %v: version --deadline answered %d %s %s", context, code, r.stdout, r.stderr)
		}
	}
}

// Through a context `help --all` lists every command the context carries, not only the short page's groups.
func TestHelpAllThroughAContextListsTheBoxCommands(t *testing.T) {
	r := newRig(t, "")
	r.save(t, "one", "d1")
	for _, flag := range []string{"--all", "--help-all"} {
		r.stdout.Reset()
		if code := r.run(t, "help", flag); code != 0 || r.got.n != 0 || !strings.Contains(r.stdout.String(), "\n  relaunch ") ||
			!strings.Contains(r.stdout.String(), "\n  login ") || strings.Contains(r.stdout.String(), "Start here") {
			t.Fatalf("help %s: %d, %d sent: %s", flag, code, r.got.n, r.stdout)
		}
	}
}

// Through a context help is text when piped too; only --json on the line makes it JSON.
func TestPipedHelpThroughAContextIsText(t *testing.T) {
	r := newRig(t, "")
	r.save(t, "one", "d1")
	r.app.getenv = func(string) string { return "" } // no FROSTLINE_OUTPUT and no terminal: calls answer JSON
	if code := r.run(t, "help"); code != 0 || strings.HasPrefix(r.stdout.String(), "{") || !strings.Contains(r.stdout.String(), "On this machine") {
		t.Fatalf("%d: %s", code, r.stdout)
	}
	r.stdout.Reset()
	if code := r.run(t, "help", "--json"); code != 0 || !strings.HasPrefix(r.stdout.String(), "{") {
		t.Fatalf("--json: %d: %s", code, r.stdout)
	}
}

// A front page answers the same here and through a context, with or without --json: `help mcp --json` was the MCP page through
// a context but the Python CLI's one-line summary here.
func TestAFrontPageIsTheSameThroughAContext(t *testing.T) {
	for _, argv := range [][]string{{"help", "mcp", "--json"}, {"--json", "help", "mcp"}, {"help", "login", "--json"}, {"help", "mcp"}} {
		box := newRig(t, "")
		box.save(t, "one", "")
		here := newRig(t, "")
		if code := box.run(t, argv...); code != 0 {
			t.Fatalf("%v through a context: %d %s", argv, code, box.stderr)
		}
		if code := here.run(t, argv...); code != 0 || *here.local != 0 {
			t.Fatalf("%v here: %d, %d sent to the CLI behind the front: %s", argv, code, *here.local, here.stderr)
		}
		if box.stdout.String() != here.stdout.String() || !strings.Contains(here.stdout.String(), "\nUsage\n") {
			t.Errorf("%v: through a context %q, here %q", argv, box.stdout.String(), here.stdout.String())
		}
	}
}

// canary r24: `help` with an option it does not take is a usage error (exit 2), here and through a context, as any verb's
// unknown flag is; it was the top page (here) and the catalog with ok (the CLI behind the front).
func TestHelpRefusesAnOptionItDoesNotTake(t *testing.T) {
	for _, context := range []bool{false, true} {
		for _, argv := range [][]string{{"--json", "help", "--no-such-option-fl"}, {"--json", "help", "up", "--zz"}, {"--json", "help", "loop", "--zz"}, {"help", "--no-such-option-fl"}} {
			r := newRig(t, "")
			if context {
				r.save(t, "one", "")
			}
			code := r.run(t, argv...)
			if code != 2 || *r.local != 0 || r.got.n != 0 {
				t.Fatalf("context %v %v: exit %d, %d local, %d remote: %s %s", context, argv, code, *r.local, r.got.n, r.stdout, r.stderr)
			}
			if argv[0] == "--json" {
				var reply map[string]any
				if err := json.Unmarshal(r.stdout.Bytes(), &reply); err != nil || reply["ok"] != false || reply["error"] != "usage" || reply["cmd"] != "help" ||
					!strings.Contains(fmt.Sprint(reply["message"]), "unrecognized arguments: --") {
					t.Fatalf("context %v %v: %s %v", context, argv, r.stdout, err)
				}
			} else if !strings.Contains(r.stderr.String(), "nrecognized arguments: --no-such-option-fl") {
				t.Fatalf("context %v %v: %s %s", context, argv, r.stdout, r.stderr)
			}
		}
		for _, argv := range [][]string{{"help", "--all"}, {"help", "--json"}, {"help", "up", "--deadline", "5"}, {"help", "--help-all"}} {
			r := newRig(t, "")
			if context {
				r.save(t, "one", "")
			}
			if code := r.run(t, argv...); code != 0 && *r.local == 0 {
				t.Errorf("context %v %v: a help line it takes exited %d: %s", context, argv, code, r.stderr)
			}
		}
	}
}
