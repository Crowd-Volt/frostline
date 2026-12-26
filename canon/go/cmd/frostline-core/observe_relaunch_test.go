package main

import (
	"bytes"
	"encoding/json"
	"fmt"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"

	"frostline/adapters/hostfacts"
	"frostline/adapters/pyruntime"
	"frostline/adapters/sqlite"
	"frostline/api/wire"
	"frostline/domain/principal"
	"frostline/service"
)

// root ruling after #1586: a record left in `relaunching` with `relaunch_abandoned` reads as abandoned, and the observation
// verbs say so and name the command that finishes it, instead of "no current device session".
func TestAnAbandonedRelaunchIsNamedWithTheCommandToRun(t *testing.T) {
	t.Parallel()
	abandoned := fmt.Errorf("read session: %w", &hostfacts.RelaunchError{Abandoned: true})
	out := captureFailure("d1", abandoned)
	if out.Err == nil || out.Err.Code != wire.CodeNoSession || out.Code != 3 || !strings.Contains(out.Err.Message, "abandoned") {
		t.Fatalf("outcome %+v", out)
	}
	for _, mode := range []struct {
		output wire.OutputMode
		want   []string
	}{
		{wire.OutputJSON, []string{`"error":"relaunch-abandoned"`, `"next":"frostline --device d1 relaunch"`, `"hint":"or take the device down if you started it"`, `"ok":false`, `"cmd":"look"`}},
		{wire.OutputHuman, []string{"x the device relaunch was abandoned", "Next:  frostline --device d1 relaunch", "Hint:  or take the device down if you started it"}},
	} {
		var stdout, stderr bytes.Buffer
		call := &service.Request{Verb: "look", Reply: wire.ReplyText, Output: mode.output, Stdout: &stdout, Stderr: &stderr}
		renderObservationFailure(call, out)
		text := stdout.String() + stderr.String()
		for _, want := range mode.want {
			if !strings.Contains(text, want) {
				t.Errorf("%v reply %q lacks %q", mode.output, text, want)
			}
		}
	}
}

func TestALiveRelaunchAndAMissingSessionStaySeparate(t *testing.T) {
	t.Parallel()
	live := captureFailure("d1", &hostfacts.RelaunchError{})
	if live.Err == nil || live.Err.Code != wire.CodeNoSession || !strings.Contains(live.Err.Message, "is relaunching") || strings.Contains(live.Err.Message, "abandoned") {
		t.Fatalf("live relaunch: %+v", live)
	}
	var detail struct{ Error, Next string }
	if err := json.Unmarshal(live.Err.Data, &detail); err != nil || detail.Error != "no-session" || detail.Next != "frostline --device d1 wait --for ready" {
		t.Fatalf("live relaunch detail %s (%v)", live.Err.Data, err)
	}
	plain := captureFailure("d1", hostfacts.ErrNoControlSession)
	if plain.Err == nil || plain.Err.Message != "no current device session" {
		t.Fatalf("no session: %+v", plain)
	}
	var stdout bytes.Buffer
	renderObservationFailure(&service.Request{Verb: "look", Reply: wire.ReplyText, Output: wire.OutputJSON, Stdout: &stdout, Stderr: &bytes.Buffer{}}, plain)
	if !strings.Contains(stdout.String(), `"next":"frostline app list"`) || !strings.Contains(stdout.String(), `"error":"no-session"`) {
		t.Fatalf("no session reply: %s", stdout.String())
	}
}

// review of #1616 nit 3: the whole path. A relaunching record on disk goes through the real look and screenshot handlers
// (OpenObservation, captureFailure, the reply), so the order of the cases that read the error is pinned too: an abandoned
// relaunch must not fall into "no current device session" because RelaunchError also matches ErrNoControlSession.
func TestARelaunchingRecordReachesTheLookAndScreenshotReply(t *testing.T) {
	t.Parallel()
	for _, tc := range []struct {
		name      string
		want      []string
		refuse    []string
		abandoned bool
		none      bool
		ended     bool
	}{
		{"abandoned", []string{`"error":"relaunch-abandoned"`, `"next":"frostline relaunch"`, `"hint":"or take the device down if you started it"`, "abandoned"}, []string{"no current device session", "is relaunching"}, true, false, false},
		{"live", []string{`"error":"no-session"`, "the device is relaunching", `"next":"frostline wait --for ready"`, `"hint":"then try again"`}, []string{"abandoned", "no current device session"}, false, false, false},
		{"none", []string{`"error":"no-session"`, "nothing has been started on this box", `"why":"never-started"`, `"next":"frostline app list"`}, []string{"no current device session", "abandoned", "relaunching"}, false, true, false},
		{"after a down", []string{`"error":"no-session"`, "Hello was stopped (down)", `"why":"down"`, `"next":"frostline up Hello"`}, []string{"no current device session", "relaunching"}, false, false, true},
	} {
		state := t.TempDir()
		agent := filepath.Join(state, "frostline-agent")
		if err := os.MkdirAll(agent, 0o700); err != nil {
			t.Fatal(err)
		}
		if err := os.Chmod(state, 0o700); err != nil { //nolint:gosec // owner-only state root for the pinned-directory check
			t.Fatal(err)
		}
		doc := map[string]any{"id": "s1", "boot_id": "b", "state": "relaunching", "frames": "/f", "run": "/r", "t_up": 5.0,
			"supervisor_pid": 7, "relaunch_t0": float64(time.Now().Unix() - 30)}
		if tc.abandoned {
			doc["relaunch_abandoned"] = map[string]any{"t0": doc["relaunch_t0"], "phase": map[string]any{}, "at": 1.0}
		}
		if tc.ended {
			doc["state"], doc["reason"], doc["app"] = "ended", "down", map[string]string{"display": "Hello"}
		}
		body, err := json.Marshal(doc)
		if err != nil {
			t.Fatal(err)
		}
		store := testOwners(t)
		if !tc.none {
			seedSession(t, store, sqlite.SoloSession, body)
		}
		uid := uint32(os.Getuid()) //nolint:gosec // a process uid is not negative
		handlers := observationHandlers(state, &legacyBridge{owners: store, r: &pyruntime.Runner{State: state}}, uid)
		for _, verb := range []string{"look"} {
			args, decodeErr := service.SchemaDecoder(catalog(), verb)(json.RawMessage(`{}`))
			if decodeErr != nil {
				t.Fatal(decodeErr)
			}
			var stdout, stderr bytes.Buffer
			call := &service.Request{
				Caller: service.Caller{Principal: principal.Principal{UID: uid}},
				Verb:   wire.VerbName(verb),
				Args:   args,
				Reply:  wire.ReplyText,
				Output: wire.OutputJSON,
				Stdout: &stdout,
				Stderr: &stderr,
				Commit: func() error { return nil },
			}
			outcome, _ := handlers[verb](t.Context(), call)        // the handler prints its answer itself
			if n := strings.Count(stdout.String(), "\n"); n != 1 { // the check for an app that has gone wrote its own answer before the read's
				t.Errorf("%s %s: %d answers, want one: %s", tc.name, verb, n, stdout.String())
			}
			if outcome.Err == nil || outcome.Err.Code != wire.CodeNoSession || outcome.Code != 3 {
				t.Fatalf("%s %s: outcome %+v", tc.name, verb, outcome)
			}
			reply := stdout.String()
			if !json.Valid(stdout.Bytes()) { // two answers of one call are no JSON, and the first of them had another next step
				t.Errorf("%s %s: not one answer: %q", tc.name, verb, reply)
			}
			for _, want := range tc.want {
				if !strings.Contains(reply, want) && !strings.Contains(strings.ReplaceAll(reply, `&`, "&"), want) {
					t.Errorf("%s %s: reply %q lacks %q", tc.name, verb, reply, want)
				}
			}
			for _, refuse := range tc.refuse {
				if strings.Contains(reply, refuse) {
					t.Errorf("%s %s: reply %q must not say %q", tc.name, verb, reply, refuse)
				}
			}
		}
	}
}
