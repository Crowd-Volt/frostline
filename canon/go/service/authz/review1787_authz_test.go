package authz

// REVIEW-1787 B1 (probe, kept as a regression test): who may type `_down-step` directly. Nobody: it is a step the core runs
// itself. The first version of this file logged that a member's own call was Allowed.

import "testing"

func TestAMemberMayNotRunDownStepOnHerOwnDevice(t *testing.T) {
	fx := &fixture{UIDs: map[string]uint32{"alice": 1001, "bob": 1002, "root1": 1003}, Admins: []string{"root1"},
		MembersField: []string{"alice", "bob", "root1"}, Owners: map[string]string{"a1": "alice", "b1": "bob"}}
	alice := Caller{Account: "alice", Team: true}
	if d := Hidden(alice, "_down-step", fx); d == nil {
		t.Fatal("Hidden(alice, _down-step) = nil: a member may type it (MEMBER_HIDDEN is the allow list)")
	}
	for _, r := range []Request{
		{Verb: "_down-step", Device: "a1"}, // her own device: finish --record FORGED ran here
		{Verb: "_down-step", Device: ""},   // no device: all-begin / all-end ran box-wide here
		{Verb: "_down-step", Device: "b1"},
		{Verb: "_down-step", Device: "b1", Force: true},
	} {
		if _, ok := Decide(alice, &r, fx).(Allowed); ok && Hidden(alice, r.Verb, fx) == nil {
			t.Errorf("%+v was allowed", r)
		}
	}
	if !InternalStep("_down-step") || !InternalStep("_warm-app") || InternalStep("down") || InternalStep("add") {
		t.Fatal("InternalStep names the steps the core runs for its own verbs")
	}
	if memberHidden("_down-step") {
		t.Fatal("_down-step is in the list of what a member may type")
	}
}
