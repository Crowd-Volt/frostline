package main

import (
	"context"
	"encoding/json"
	"os"
	"path/filepath"
	"slices"
	"strings"
	"testing"
	"time"

	"frostline/adapters/hostfacts"
	"frostline/adapters/pyruntime"
	"frostline/api/local"
	"frostline/domain/model"
	"frostline/service"
	lifecycleverbs "frostline/service/verbs/lifecycle"
)

// rowanIsUp is a host on which whoever the core takes for an account has one live device, rowan: an up or a down that took
// sudo's account (or any account) for the service user's own call would land there.
type rowanIsUp struct{}

func (rowanIsUp) OwnLive(context.Context, string) ([]string, error)          { return []string{"rowan"}, nil }
func (rowanIsUp) RunOwned(context.Context, string, string) (bool, error)     { return false, nil }
func (rowanIsUp) Started(context.Context, string) (bool, error)              { return true, nil }
func (rowanIsUp) TimeScale(context.Context, string) (model.TimeScale, error) { return 1, nil }

// Root ruling r17e (canary 11-29, 4.38.8 check 4): `sudo -u frostline frostline up` and then `down` the same way must land on one
// device. While `up` was the Python CLI's it acted for SUDO_USER on that admin's device, and the core's `down` on the solo one,
// so every launch outlived its down. Both are the core's now: the caller is the connected service account, which is no person,
// and both mean the box's solo session (the record "@solo"), through the real verbs and the real host step adapters.
func TestUpAndDownOfTheServiceAccountLandOnTheSoloSession(t *testing.T) {
	t.Parallel()
	dir := t.TempDir()
	steps := filepath.Join(dir, "steps")
	wrapper := filepath.Join(dir, "frostline")
	must(t, writeExec(wrapper, []byte(`#!/bin/sh
body=$(cat)
printf '%s|%s|%s\n' "${SUDO_USER-unset}" "$*" "$body" >> '`+steps+`'
case "$body" in
  *'"method":"boot.launch"'*) echo '{"launch":{"session":"s1","wait_s":0.2,"pid":1,"token":{}}}' ;;
  *'"method":"boot.settle"'*) echo '{"ok":true,"session":"s1","state":"ready"}' ;;
  *'"method":"stop.finish"'*) echo '{"ok":true,"session":"s1","state":"ended"}' ;;
  *) echo '{}' ;;
esac
`), 0o700))
	uid, gid, name := me(t)
	var state string
	b := newBoxPark(t, true, 5*time.Second, nil, nil, nil, nil, func(cfg *service.Config) {
		host, ok := cfg.Facts.(hostfacts.Host)
		if !ok {
			t.Fatal("the box's facts are not the host's")
		}
		state = host.State
		// a team box (frostline-users lists this account) whose connected peer is the service account itself
		cfg.Admission = local.NewAdmission(local.StaticPolicy(local.Policy{SvcUID: uid, UsersGID: u32(gid)}), local.SystemAccounts())
		cfg.Sessions = rowanIsUp{}
		catalogRows, err := service.ManifestFromSchema(catalog())
		must(t, err)
		var rows []service.Verb
		for _, verb := range []string{"up", "down"} {
			row, found := catalogRows.Lookup(verb)
			if !found || row.Impl != service.ImplGo {
				t.Fatalf("the catalog's %s is not the core's: %+v", verb, row)
			}
			rows = append(rows, row)
		}
		cfg.Verbs = service.NewManifest(rows, nil)
		decode := service.NativeDecoders(catalog())
		cfg.Decoders = map[string]service.ArgsDecoder{"up": decode["up"], "down": decode["down"]}
		runner := &pyruntime.Runner{Wrapper: wrapper, Home: dir, State: state, SvcName: name, SvcHome: dir, RuntimeDir: "/run/user/0"}
		sessions := &lifecycleverbs.Session{Store: stateStore(t, state), State: state}
		reads := lifecycleverbs.Reads{Judge: func() service.Judge { return service.Judge{Procfs: t.TempDir(), Now: time.Now()} }, Now: time.Now}
		up := &lifecycleverbs.Up{Runtime: pyruntime.Runtime{CLI: runner}, Sessions: sessions, Reads: reads}
		down := &lifecycleverbs.Down{Stopper: pyruntime.Runtime{CLI: runner}, Sessions: sessions, Reads: reads,
			Claim: func(context.Context, string, time.Duration) (func(), error) { return func() {}, nil },
			Exit:  func(context.Context, int, time.Duration) (bool, error) { return true, nil }}
		cfg.Natives, err = service.NewNatives(up.Native(), down.Native())
		must(t, err)
	})
	// what the launch's supervisor records, under the solo session's key and no device's
	seedSolo(t, state, []byte(`{"id":"s1","state":"launching"}`))
	if wrote, _, err := stateStore(t, state).MergeSession(t.Context(), "@solo", []byte(`{"id":"s1","state":"ready"}`), []string{"state"},
		map[string]json.RawMessage{"id": json.RawMessage(`"s1"`)}); err != nil || !wrote {
		t.Fatalf("the runner's ready: %v %v", wrote, err)
	}
	run := func(verb, args string) []string {
		t.Helper()
		must(t, os.RemoveAll(steps))
		r := roundTrip(t, b.sock, call(verb, "", args, nil))
		if r.exit == nil || r.exit.Code != 0 {
			t.Fatalf("%s as the service account: %+v out=%q err=%q", verb, r.exit, r.out, r.errText)
		}
		raw, err := os.ReadFile(steps) //nolint:gosec // this test's own file
		must(t, err)
		return strings.Split(strings.TrimSpace(string(raw)), "\n")
	}
	// a launch step with no device and no account is the step's own CLI as the service user: the solo session
	// (test_up_steps_core_only holds the CLI's half). A `down` step names the same session with --solo.
	for _, tc := range []struct{ verb, args, step string }{
		{"up", `{"target":"Demo"}`, "unset|_runtime up|"},
		{"down", `{}`, "unset|--solo _runtime down|"},
	} {
		got := run(tc.verb, tc.args)
		for _, line := range got {
			if !strings.HasPrefix(line, tc.step) || strings.Contains(line, "--device") {
				t.Errorf("%s ran a step that is not the solo session's, as no person: %q", tc.verb, line)
			}
		}
		if tc.verb == "down" && !slices.ContainsFunc(got, func(line string) bool { return strings.Contains(line, `"sid":"s1"`) }) {
			t.Errorf("down did not stop the session recorded for the solo session: %q", got)
		}
	}
}
