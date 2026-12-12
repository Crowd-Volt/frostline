package main

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"os"
	"path/filepath"
	"strings"
	"testing"

	"frostline/cli/arbiter"
)

// refusingArbiter is an arbiter that refuses every call with err and records that it was asked.
type refusingArbiter struct {
	err   error
	asked int
}

func (a *refusingArbiter) TeamLs(context.Context) (arbiter.Listing, error) {
	a.asked++
	return arbiter.Listing{}, a.err
}

func (a *refusingArbiter) TeamAdd(context.Context, string) (arbiter.Member, error) {
	a.asked++
	return arbiter.Member{}, a.err
}

func (a *refusingArbiter) TeamRemove(context.Context, string, bool, bool) (arbiter.Removed, error) {
	a.asked++
	return arbiter.Removed{}, a.err
}

func (a *refusingArbiter) TeamSetMember(context.Context, string, *int, *bool) (arbiter.Member, error) {
	a.asked++
	return arbiter.Member{}, a.err
}

func (a *refusingArbiter) TeamSetBox(context.Context, int, string) (arbiter.Box, error) {
	a.asked++
	return arbiter.Box{}, a.err
}

func (a *refusingArbiter) TeamEnroll(context.Context, string, string, string) (json.RawMessage, error) {
	a.asked++
	return nil, a.err
}

func (a *refusingArbiter) Devices(context.Context, bool) ([]arbiter.Device, error) {
	a.asked++
	return nil, a.err
}

func teamFront(t *testing.T, uid int, env map[string]string, asker *refusingArbiter) (*frontend, *bytes.Buffer, *bytes.Buffer) {
	t.Helper()
	var out, errs bytes.Buffer
	app := &frontend{stdout: &out, stderr: &errs, uid: func() int { return uid }, arbiter: asker,
		getenv:    func(k string) string { return env[k] },
		lookupEnv: func(k string) (string, bool) { v, ok := env[k]; return v, ok }}
	app.admin.ListenFile = filepath.Join(t.TempDir(), "absent")
	return app, &out, &errs
}

func routeTeam(app *frontend, jsonMode bool, argv ...string) int {
	argv = append([]string{"team"}, argv...)
	code, handled := app.routeCaller(context.Background(), "/kit", argv, argv, "", jsonMode)
	if !handled {
		return -1
	}
	return code
}

// `team` is the front's own verb: a gated origin is refused before anything reaches the arbiter, a member who is not root is told
// plainly, and an arbiter's refusal is a command error (JSON too) that says what to try.
func TestTeamIsTheFrontsOwnVerb(t *testing.T) {
	for name, env := range map[string]map[string]string{
		"ssh forced command": {"SSH_ORIGINAL_COMMAND": "frostline team add alice"},
		"mcp child":          {"FROSTLINE_MCP_CHILD": "1"},
		"code mode":          {"FROSTLINE_RUN_ID": "r1"},
		"serve child":        {"FROSTLINE_SERVE_CHILD": "1"},
	} {
		asker := &refusingArbiter{}
		app, _, errs := teamFront(t, 0, env, asker)
		if code := routeTeam(app, false, "ls"); code != 2 || asker.asked != 0 || !strings.Contains(errs.String(), "direct shell") {
			t.Errorf("%s: code %d asked %d err %q", name, code, asker.asked, errs)
		}
	}
	asker := &refusingArbiter{}
	app, _, errs := teamFront(t, 1000, nil, asker)
	if code := routeTeam(app, false, "add", "alice", "--host", "h"); code != 2 || asker.asked != 0 || !strings.Contains(errs.String(), "need root") {
		t.Fatalf("a member's change: code %d asked %d err %q", code, asker.asked, errs)
	}
	asker = &refusingArbiter{err: &arbiter.Refusal{Code: arbiter.CodeNoTeam, Message: "personal box"}}
	app, out, errs := teamFront(t, 0, nil, asker)
	if code := routeTeam(app, true, "ls"); code != 1 || asker.asked != 1 || !strings.Contains(errs.String(), "Personal box") ||
		!strings.Contains(out.String(), `"cmd":"team"`) || !strings.Contains(out.String(), `"message":"personal box"`) {
		t.Fatalf("a refusal: code %d out %q err %q", code, out, errs)
	}
	asker = &refusingArbiter{err: errors.New("x")}
	app, _, _ = teamFront(t, 0, nil, asker)
	if code := routeTeam(app, false, "bogus"); code != 2 || asker.asked != 0 {
		t.Fatalf("usage: code %d asked %d", code, asker.asked)
	}
}

// Without a test arbiter the front asks the real socket: absent here, which the verb says how to look at.
func TestTeamWithoutTheNamespaceServiceSaysSo(t *testing.T) {
	if _, err := os.Stat("/run/frostline-nsd/nsd.sock"); err == nil {
		t.Skip("this box runs the namespace service")
	}
	app, _, errs := teamFront(t, 0, nil, nil)
	app.arbiter = nil
	if code := routeTeam(app, false, "ls"); code != 1 || !strings.Contains(errs.String(), "frostline-nsd.socket") {
		t.Fatalf("code %d err %q", code, errs)
	}
}

// `serve invite` is routed to the owner's invite before the serve verbs, and only a direct shell gets past the front: an
// extension child, which the other serve changes let through, mints nothing.
func TestServeInviteWantsADirectShell(t *testing.T) {
	for name, env := range map[string]map[string]string{
		"extension child":    {"FROSTLINE_EXTENSION_CHILD": "1"},
		"ssh forced command": {"SSH_ORIGINAL_COMMAND": "frostline serve invite"},
		"mcp child":          {"FROSTLINE_MCP_CHILD": "1"},
		"serve child":        {"FROSTLINE_SERVE_CHILD": "1"},
	} {
		app, _, errs := teamFront(t, 1000, env, &refusingArbiter{})
		argv := []string{"serve", "invite", "--host", "127.0.0.1"}
		code, handled := app.routeCaller(context.Background(), "/kit", argv, argv, "", false)
		if !handled || code != 2 || !strings.Contains(errs.String(), "invite requires a direct shell") {
			t.Errorf("%s: handled %t code %d err %q", name, handled, code, errs)
		}
	}
	app, out, errs := teamFront(t, 0, nil, &refusingArbiter{})
	argv := []string{"serve", "invite"}
	if code, handled := app.routeCaller(context.Background(), "/kit", argv, argv, "", true); !handled || code != 2 || !strings.Contains(errs.String(), "not as root") ||
		!strings.Contains(out.String(), `"cmd":"serve"`) {
		t.Fatalf("root: handled %t code %d out %q err %q", handled, code, out, errs)
	}
}
