//go:build linux

package run

import (
	"context"
	"slices"
	"strings"
	"testing"
	"time"

	"frostline/codemode/runjson"
)

// d.fork() in a script (DESIGN-multidev 2a, 2c): the prelude hands back a handle on the fork, and a script's forks end with
// the run: the broker sends --ends run --for-run RUN and the core downs them when the run ends. The broker keeps no list of
// them: its teardown stops nothing of a fork's (test_codemode_fork.py, ported).

// forkReply is the core's answer to a fork of one device named name.
func forkReply(name string) runjson.Object {
	row := runjson.Object{"device": name, "ok": true, "up_s": 4.2, "landed": runjson.Object{"on": "first-screen", "matches_parent": true}}
	return runjson.Object{"ok": true, "cmd": "fork", "action": "fork", "parent": "d1", "paused_ms": 60, "waited_ms": 4100,
		"devices": []any{row}, "device": name}
}

// forkFlag is the value of option name in argv (--name VALUE or --name=VALUE), "" with ok false when absent.
func forkFlag(argv []string, name string) (string, bool) {
	for i, word := range argv {
		if word == name && i+1 < len(argv) {
			return argv[i+1], true
		}
		if value, ok := strings.CutPrefix(word, name+"="); ok {
			return value, true
		}
	}
	return "", false
}

// forkCall is the first argv the device got for verb.
func forkCall(t *testing.T, device *fakeDevice, verb string) []string {
	t.Helper()
	for _, argv := range device.calls() {
		if v, _ := verbOf(argv); v == verb {
			return argv
		}
	}
	t.Fatalf("no %s call in %q", verb, device.calls())
	return nil
}

// forkDowns is every cleanup call (the Python broker's cleanup_cli): the broker's own downs at its teardown.
func forkDowns(device *fakeDevice) [][]string {
	device.mu.Lock()
	defer device.mu.Unlock()
	var downs [][]string
	for i, opts := range device.opts {
		if opts.Cleanup {
			downs = append(downs, device.argvs[i])
		}
	}
	return downs
}

func forkRun(t *testing.T, script string, device *fakeDevice, deadline time.Time) *guestRun {
	t.Helper()
	return runGuest(t, script, device, &guestOptions{opts: &BrokerOptions{RunID: "r-fork", Deadline: deadline}})
}

func TestGuestForkIsADeviceHandleThatEndsWithTheRun(t *testing.T) {
	device := newDevice(map[string]guestReply{"fork": forkReply("d1-f1")})
	run := forkRun(t, "const f = d.fork(); f.look(); return {name: f.forked.devices[0].device, paused: f.forked.paused_ms}", device,
		time.Now().Add(150*time.Second))
	if got := run.value(t); !jsonEqual(t, got, runjson.Object{"name": "d1-f1", "paused": 60}) {
		t.Fatalf("value %v", got)
	}
	fork := forkCall(t, device, "fork")
	if parent, _ := forkFlag(fork, "--device"); parent != "d1" { // the parent is the call's device
		t.Fatalf("fork %q", fork)
	}
	ends, _ := forkFlag(fork, "--ends")
	forRun, _ := forkFlag(fork, "--for-run")
	if ends != "run" || forRun != "r-fork" {
		t.Fatalf("fork %q", fork)
	}
	if look, _ := forkFlag(forkCall(t, device, "look"), "--device"); look != "d1-f1" { // the handle drives the fork, not the parent
		t.Fatalf("look on %q", look)
	}
	run.broker.Teardown(context.Background())
	if downs := forkDowns(device); len(downs) != 0 { // the core downs a run's forks, not the broker
		t.Fatalf("downs %q", downs)
	}
}

func TestGuestForkWaitAndNamePassThroughAndAFailedForkThrows(t *testing.T) {
	device := newDevice(map[string]guestReply{"fork": forkReply("x1")})
	run := forkRun(t, "return d.fork({name: 'x1', wait: 0}).forked.waited_ms", device, time.Time{})
	if got := run.value(t); !jsonEqual(t, got, 4100) {
		t.Fatalf("value %v", got)
	}
	fork := forkCall(t, device, "fork")
	if wait, _ := forkFlag(fork, "--wait"); wait != "0" || fork[len(fork)-1] != "x1" {
		t.Fatalf("fork %q", fork)
	}
	failed := newDevice(map[string]guestReply{"fork": runjson.Object{"ok": false, "cmd": "fork", "error": "busy", "message": "slots"}})
	run = forkRun(t, "try { d.fork() } catch (e) { return e.code }", failed, time.Time{})
	if run.status != 0 || strings.TrimSpace(run.out) != "busy" {
		t.Fatalf("exit %d: %s", run.status, run.out)
	}
	run.broker.Teardown(context.Background())
	if downs := forkDowns(failed); len(downs) != 0 {
		t.Fatalf("downs %q", downs)
	}
}

func TestGuestForkABadOptionNeverReachesTheCLI(t *testing.T) {
	for _, script := range []string{"d.fork({count: 2})", "d.fork({minutes: 5})", "d.fork({ends: 'forever'})", "d.fork({name: '../x'})"} {
		t.Run(script, func(t *testing.T) {
			device := newDevice(map[string]guestReply{"fork": forkReply("x")})
			run := forkRun(t, script+"; return 1", device, time.Time{})
			if run.status == 0 {
				t.Fatalf("the run passed: %s", run.out)
			}
			if slices.Contains(device.asked(), "fork") {
				t.Fatalf("a fork reached the CLI: %q", device.calls())
			}
		})
	}
}

func TestGuestForkEndsSessionIsLeftToTheSession(t *testing.T) {
	device := newDevice(map[string]guestReply{"fork": forkReply("keep")})
	run := forkRun(t, "return d.fork({name: 'keep', ends: 'session'}).forked.devices.length", device, time.Now().Add(60*time.Second))
	if got := run.value(t); !jsonEqual(t, got, 1) {
		t.Fatalf("value %v", got)
	}
	fork := forkCall(t, device, "fork")
	if ends, _ := forkFlag(fork, "--ends"); ends != "session" {
		t.Fatalf("fork %q", fork)
	}
	if _, has := forkFlag(fork, "--for-run"); has {
		t.Fatalf("fork %q", fork)
	}
	run.broker.Teardown(context.Background())
	if downs := forkDowns(device); len(downs) != 0 {
		t.Fatalf("downs %q", downs)
	}
}
