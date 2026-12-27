//go:build linux

package run

import (
	"reflect"
	"strings"
	"testing"
)

// An agent session's device list carries each row's role and what ends it (DESIGN-multidev 4a.6): the broker keeps them.
func TestDeviceListRolesReachTheScript(t *testing.T) {
	reply := map[string]any{"ok": true, "devices": []any{
		map[string]any{"device": "a-sessa", "state": "ready", "role": "session", "ends": "session", "prefix": "/s/x"},
		map[string]any{"device": "b", "state": "ready", "role": "started", "ends": "session"},
		map[string]any{"device": "named", "state": "ready", "role": "session", "ends": nil},
	}}
	want := []any{
		map[string]any{"device": "a-sessa", "state": "ready", "role": "session", "ends": "session"},
		map[string]any{"device": "b", "state": "ready", "role": "started", "ends": "session"},
		map[string]any{"device": "named", "state": "ready", "role": "session", "ends": nil},
	}
	if rows := deviceReply("device_list", reply)["devices"]; !reflect.DeepEqual(rows, want) {
		t.Fatalf("rows %v, want %v", rows, want)
	}
}

func TestDeviceStatusKeepsTheStandbyMark(t *testing.T) {
	reply := map[string]any{"ok": true, "state": "booting", "device": "a", "standby": true, "supervisor_alive": true}
	if got := deviceReply("inspect", reply)["standby"]; got != true {
		t.Fatalf("standby %v", got)
	}
	if _, kept := deviceReply("inspect", map[string]any{"ok": true, "state": "ready"})["standby"]; kept {
		t.Fatal("a reply without standby gained one")
	}
}

const webglNote = "relaunch restarted the device (down, then up) to turn WebGL on for this app: it took longer."

// Code Mode keeps only named fields of a lifecycle reply: what the core says of WebGL must be among them, or d.relaunch() cannot
// say it restarted the device and d.status() cannot say a launch lacks it.
func TestWebGLRestartReachesTheScript(t *testing.T) {
	reply := map[string]any{"ok": true, "restarted": true, "replaced": "device", "why": "WebGL", "session": "s2", "relaunch_s": 14.2,
		"webgl": map[string]any{"on": true, "by": "learned", "path": "/s/x"}, "webgl_note": webglNote}
	out := deviceReply("relaunch", reply)
	if out["replaced"] != "device" || out["why"] != "WebGL" || out["restarted"] != true || out["session"] != "s2" || out["webgl_note"] != webglNote ||
		!reflect.DeepEqual(out["webgl"], map[string]any{"on": true, "by": "learned"}) {
		t.Fatalf("relaunch reply %v", out)
	}
}

// An agent adds a new build and calls d.up() while its device still runs the one before: `already: true` alone looks like the new one.
func TestAnOlderBuildOnTheDeviceReachesTheScript(t *testing.T) {
	const older = "d1 runs build aaaaaaaaaaaa of My App, and bbbbbbbbbbbb is filed now; to start that one: d.down(), then this up again"
	build := map[string]any{"runs": strings.Repeat("a", 64), "filed": strings.Repeat("b", 64), "same": false}
	reply := map[string]any{"ok": true, "already": true, "newer_build": older,
		"build": map[string]any{"runs": build["runs"], "filed": build["filed"], "same": false, "path": "/s/x"}}
	if out := deviceReply("up", reply); out["newer_build"] != older || out["already"] != true || !reflect.DeepEqual(out["build"], build) {
		t.Fatalf("up reply %v", out)
	}
	const own = "nothing is filed as Runner now; this is the run's own app, dev.test.mine, from its copy"
	at := map[string]any{"run": "0123456789ab", "state": "the cart", "step": 3, "via": "replay", "ms": 812.5, "paused": true,
		"own_copy": own, "other_build": "not the build of the run", "newer_build": older}
	sent := map[string]any{"fallback": "copy d1-c1 could not be thawed (open /s/x: no such file)", "bits": 3}
	for k, v := range at {
		sent[k] = v
	}
	if got := deviceReply("up", map[string]any{"ok": true, "reached": sent})["reached"]; !reflect.DeepEqual(got, at) {
		t.Fatalf("up with a state: %v", got)
	}
	for _, field := range []string{"build", "newer_build", "reached"} {
		if _, kept := deviceReply("up", map[string]any{"ok": true, "already": true})[field]; kept {
			t.Fatal(field, "named without one")
		}
	}
}

func TestWebGLStatusAndUpSayTheRunningLaunch(t *testing.T) {
	reply := map[string]any{"ok": true, "webgl": map[string]any{"on": false, "next_up": true, "by": "set"}}
	for _, op := range []string{"inspect", "up"} {
		if got := deviceReply(op, reply)["webgl"]; !reflect.DeepEqual(got, map[string]any{"on": false, "next_up": true, "by": "set"}) {
			t.Fatalf("%s webgl %v", op, got)
		}
	}
	if _, kept := deviceReply("down", reply)["webgl"]; kept {
		t.Fatal("down kept webgl")
	}
}

// `up` met fakes that waited for the device: a script that did not ask for them must hear it.
func TestWaitingFakesReachTheScript(t *testing.T) {
	const said = "1 fake that waited for this start answers in the server's place"
	if out := deviceReply("up", map[string]any{"ok": true, "fakes": said}); out["fakes"] != said {
		t.Fatalf("up reply %v", out)
	}
}
