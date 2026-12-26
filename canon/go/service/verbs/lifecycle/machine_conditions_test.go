package lifecycleverbs

import (
	"testing"
	"time"

	"frostline/domain/nextstep"
	"frostline/private"
	"frostline/service"
)

// What does not keep an up out of the machine, as the runtime decides it (up_effects.reserve_launch): a spare phone that no up has claimed, and
// for a phone without a name a tool and an add's first launch.
func TestWhatKeepsNobodyOut(t *testing.T) {
	spare := map[string]any{"standby": map[string]any{"claimed_at": 0.0}}
	for _, c := range []struct {
		of           map[string]any
		name, device string
		kept         bool
	}{
		{name: "a phone with a name", kept: true},
		{name: "a phone with a name, for another name", device: "d2"},
		{name: "a spare one", of: spare},
		{name: "a claimed one", of: map[string]any{"standby": map[string]any{"claimed_at": 5.0}}, kept: true},
		{name: "a tool", of: map[string]any{"exec_host": map[string]any{"argv": "x"}}},
		{name: "a unit test", of: map[string]any{"xct": "Tests"}},
		{name: "an add's first launch", of: map[string]any{"id": addWarmUp + "x"}},
	} {
		p := newPhones()
		p.start("d1", c.of)
		held, err := p.up().keepOut(t.Context(), c.device)
		if err != nil || (len(held) > 0) != c.kept {
			t.Errorf("%s keeps %q out: %d phones, %v", c.name, c.device, len(held), err)
		}
	}
}

// The refusal of an up whose arguments no answer repeats has no command, and says no more about one.
func TestARefusalWithoutACommandSpeaksOfNone(t *testing.T) {
	p := newPhones(soloKey)
	f := service.Fail(service.ClassBusy, "the box is held")
	f.Set(machineWait, mustRaw("machine"))
	f.Step = nextstep.Words("give the same up again with --queue 600")
	p.up().sayMachineBusy(t.Context(), &service.Request{}, f, "d1", 0)
	if said := f.Said(); said.Next != "" || said.Hint != "give the same up again with --queue 600" {
		t.Errorf("next %q, hint %q", said.Next, said.Hint)
	}
}

// Who started a private phone is not said to a call without its key, whatever let the call come so far.
func TestAPrivatePhonesStarterIsNotTold(t *testing.T) {
	book := private.Open(t.TempDir())
	if _, err := book.Give("safe", testKey, time.Now()); err != nil {
		t.Fatal(err)
	}
	raw, _, _ := newPhones("safe").Get(t.Context(), "safe")
	for key, told := range map[string]bool{testKey: true, "": false} {
		c := &service.Request{}
		c.SetKey(book, key)
		if got := (&Reads{}).starterFields(c, "safe", raw); (got["started_by"] != nil) != told {
			t.Errorf("with key %v: %v", key != "", got)
		}
	}
}

// An app that ended and was started again runs; one that ended again after that does not.
func TestAnAppThatWasStartedAgainRuns(t *testing.T) {
	exit := map[string]any{"pid": 41.0}
	again := map[string]any{"from_pid": 41.0, "pid": 52.0}
	for _, c := range []struct {
		doc    map[string]any
		name   string
		exited bool
	}{
		{map[string]any{"state": "ready", "app_exit": exit}, "it ended", true},
		{map[string]any{"state": "ready", "app_exit": exit, "relaunches": []any{again}}, "it was started again", false},
		{map[string]any{"state": "ready", "app_exit": map[string]any{"pid": 52.0}, "relaunches": []any{again}}, "the one started again ended too", true},
	} {
		if got := appExited(c.doc); got != c.exited {
			t.Errorf("%s: %v", c.name, got)
		}
	}
}
