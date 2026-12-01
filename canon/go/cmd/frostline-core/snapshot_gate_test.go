package main

import (
	"strings"
	"testing"

	"frostline/api/wire"
)

// snapshotForms is every form of `snapshot`: the thread snapshot (no action) and the four actions on saved data.
var snapshotForms = map[string]string{ //nolint:gochecknoglobals // a constant table
	"the thread snapshot": `{}`,
	"list":                `{"action":"list"}`,
	"save":                `{"action":"save","snapshot_name":"fresh","snapshot_app":"Demo"}`,
	"restore":             `{"action":"restore","snapshot_name":"fresh"}`,
	"rm":                  `{"action":"rm","snapshot_name":"fresh"}`,
}

// Every form of `snapshot` refuses member B on member A's device (with --force too: only an admin's counts) and a Code Mode
// run on it or on a foreign run of B's own device, before the host step is asked. The control is B's own device with B's live
// run, which the gate lets through.
func TestSnapshotRefusesAnotherMembersDeviceAndAForeignRunInEveryForm(t *testing.T) {
	g := newGateBox(t)
	for form, args := range snapshotForms {
		t.Run(form, func(t *testing.T) {
			member := call("snapshot", "alice", args, nil)
			forced := call("snapshot", "alice", strings.Replace(args, "{", `{"force":true,`, 1), nil)
			if args == `{}` {
				forced = call("snapshot", "alice", `{"force":true}`, nil)
			}
			codeMode := call("snapshot", "alice", args, nil)
			codeMode.Origin = wire.OriginCodeMode
			foreign := call("snapshot", g.foreign, args, nil)
			foreign.Origin = wire.OriginCodeMode
			for what, c := range map[string]wire.Call{"as member B on member A's device": member, "with --force on member A's device": forced,
				"in a Code Mode run on member A's device": codeMode, "in a Code Mode run on a foreign run of B's device": foreign} {
				if r := roundTrip(t, g.sock, c); !denied(r) {
					t.Errorf("%s %s was not refused: exit %+v out %q err %q", form, what, r.exit, r.out, r.errText)
				}
			}
			if r := roundTrip(t, g.sock, call("snapshot", g.own, args, nil)); denied(r) {
				t.Errorf("%s refused member B on B's own device with B's live run: %q", form, r.out+r.errText)
			}
		})
	}
}
