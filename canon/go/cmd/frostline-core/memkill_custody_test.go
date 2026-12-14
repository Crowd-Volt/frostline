package main

import (
	"context"
	"encoding/json"
	"strings"
	"testing"

	"frostline/api/wire"
	"frostline/domain/model"
	"frostline/ports"
	"frostline/service"
)

// A device the kernel ended at its memory ceiling tells its kill only to a caller custody lets reach the device: another agent
// session's call is refused for custody first, and that refusal says nothing of the kill. The owner's call gets when, how much
// and the app, and never a pid (root's ruling on STEAL-4 P1: an unprivileged account cannot read the kernel's line that names it).
func TestAMemoryKillIsToldOnlyToACallerWhoMayReachTheDevice(t *testing.T) {
	killed := &service.MemoryKillGate{Killed: func(context.Context, model.DeviceID) (ports.MemoryKill, bool, error) {
		return ports.MemoryKill{Session: "s-killed", App: "Big Feed", Peak: 3_900_000_000, Limit: 4_000_000_000, Kills: 1}, true, nil
	}}
	g := newGateBox(t, func(c *service.Config) { c.MemoryKill = killed })
	agentBook(t, g)
	args := string(minimalArguments(t, "look"))
	other := agentCall("look", deviceOfB, args, sessionA, wire.OriginCodeMode)
	r := g.send(t, "look", &other)
	text := r.out + r.errText
	if r.exit != nil && r.exit.Error != nil {
		text += r.exit.Error.Message + string(r.exit.Error.Data)
	}
	if !custodyRefused(r) || strings.Contains(text, "memory") || strings.Contains(text, "Big Feed") || strings.Contains(text, "s-killed") {
		t.Fatalf("another session's look on the killed device: %q", text)
	}
	own := codeModeCall("look", deviceOfB, ownArguments(t, "look", args, deviceOfB, sessionB), sessionB)
	r = g.send(t, "look", &own)
	if r.exit == nil || r.exit.Error == nil || !strings.Contains(r.exit.Error.Message, "memory ceiling") {
		t.Fatalf("the owner's look on the killed device: %+v %q", r.exit, r.out+r.errText)
	}
	var data map[string]json.RawMessage
	if err := json.Unmarshal(r.exit.Error.Data, &data); err != nil {
		t.Fatalf("the refusal's data: %v (%s)", err, r.exit.Error.Data)
	}
	var kill map[string]any
	if err := json.Unmarshal(data["memory_kill"], &kill); err != nil || kill["app"] != "Big Feed" || kill["peak_bytes"] != 3.9e9 {
		t.Fatalf("memory_kill %s: %v", data["memory_kill"], err)
	}
	if _, has := data["pid"]; has {
		t.Errorf("the refusal names a pid: %s", r.exit.Error.Data)
	}
	if _, has := kill["pid"]; has {
		t.Errorf("memory_kill names a pid: %s", data["memory_kill"])
	}
	if g.spy.ranCount("look") != 0 {
		t.Error("look's handler ran on a killed device")
	}
}
