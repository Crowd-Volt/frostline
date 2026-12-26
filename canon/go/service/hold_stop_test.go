package service

import (
	"context"
	"errors"
	"testing"

	"frostline/api/wire"
)

// A take stops the inputs agents are still sending to that device, and nothing else: not another device's, not a person's, and
// never a launch, which half done would leave a broken device.
func TestATakeStopsOnlyTheAgentsInputsOnThatDevice(t *testing.T) {
	s := &Server{inflight: map[wire.CallID]*running{}}
	causes := map[string]context.Context{}
	add := func(id, verb, device string, agent bool) {
		ctx, cancel := context.WithCancelCause(context.Background())
		t.Cleanup(func() { cancel(nil) })
		call := &Request{Verb: wire.VerbName(verb), Device: wire.DeviceID(device)}
		call.RunOwnerOnly = agent
		s.inflight[wire.CallID(id)] = &running{cancel: cancel, call: call}
		causes[id] = ctx
	}
	add("type", "type", "b", true)
	add("tap", "tap", "b", true)
	add("other device", "type", "c", true)
	add("a person", "type", "b", false)
	add("launch", "up", "b", true)
	add("look", "look", "b", true)
	s.stopAgents("b")
	for id, ctx := range causes {
		want := id == "type" || id == "tap"
		if got := errors.Is(context.Cause(ctx), errPersonTook); got != want {
			t.Errorf("%s stopped = %v, want %v", id, got, want)
		}
	}
}

// A wait beside an `up` asks for it: the `up` of that very device, for as long as its call is answered.
func TestAnUpIsUnderWayWhileItsCallIsAnswered(t *testing.T) {
	s := &Server{inflight: map[wire.CallID]*running{
		"1": {call: &Request{Verb: "up", Device: "b"}}, "2": {call: &Request{Verb: "wait", Device: "c"}}, "3": {call: &Request{Verb: "down", Device: "d"}}}}
	for device, want := range map[wire.DeviceID]bool{"b": true, "c": false, "d": false, "": false} {
		if got := s.upUnderWay(device); got != want {
			t.Errorf("device %q: %v, want %v", device, got, want)
		}
	}
	delete(s.inflight, "1")
	if s.upUnderWay("b") {
		t.Error("an `up` that has answered is still under way")
	}
}

// The agent hears that a person took over and that part of its input may have landed; an input that had finished keeps its answer.
func TestAStoppedInputSaysAPersonTookTheDevice(t *testing.T) {
	s := &Server{}
	ctx, cancel := context.WithCancelCause(context.Background())
	cancel(errPersonTook)
	out := s.settle(ctx, Reply{Started: true, Code: 1}, true)
	if out.Err == nil || out.Err.Effect != wire.EffectUnknown || out.Code == 0 {
		t.Fatalf("a stopped input answered %+v", out)
	}
	if done := s.settle(ctx, Reply{Started: true}, true); done.Err != nil || done.Code != 0 {
		t.Fatalf("a finished input answered %+v", done)
	}
}
