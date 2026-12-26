package service

import (
	"bytes"
	"encoding/json"
	"testing"

	"frostline/api/wire"
	"frostline/domain/principal"
	"frostline/domain/status"
)

// The exit status of a failure comes from its class and from nowhere else: this is frostline_core.EXIT, the exits every family
// answered with before they shared it.
func TestEveryClassHasOneExitStatus(t *testing.T) {
	t.Parallel()
	for class, want := range map[Class]int{
		ClassUsage: 2, ClassPermission: 2, ClassNoSession: 3, ClassSession: 3, ClassStaleSession: 3, ClassBusy: 4, ClassFull: 4, ClassTimeout: 5,
		ClassGone: 6, ClassNotFound: 7, ClassLaunchFailed: 8, ClassDisk: 9, ClassVerify: 10, ClassUnsupported: 12, ClassNoFirstFrame: 12,
		ClassAmbiguous: 13, ClassAudit: 14, ClassNotNavigated: 15, ClassExpectation: 16, ClassStill: 17, ClassNoEffect: 18, ClassDeviceFailed: 20,
		ClassOutcomeUnknown: 20, ClassToolFailed: 21, ClassEvidence: 21, ClassInternal: 22, ClassServiceRestarting: 22, ClassStage: 125,
		ClassCallerIO: principal.RefusedExit, ClassRefused: principal.RefusedExit, ClassInterrupted: 130, ClassFailed: 1, ClassFindings: 1,
		Class("cleanup-failed"): 1, Class("a class no table names"): 1,
	} {
		if got := ExitFor(class); got != want {
			t.Errorf("%s exits %d, want %d", class, got, want)
		}
	}
}

func TestEveryWireCodeIsAClassWhoseCodeItIs(t *testing.T) {
	t.Parallel()
	for _, code := range wire.Codes {
		if got := ClassOf(code).Code(); got != code {
			t.Errorf("code %s -> class %s -> code %s", code, ClassOf(code), got)
		}
	}
}

func TestAFailureAnswersWithItsObjectItsLinesAndItsExit(t *testing.T) {
	t.Parallel()
	f := Fail(ClassNotFound, "no label LOGIN").WithText("why", "x").WithInts("screen", []int64{402, 874}).Took(12.34)
	f.Next = "frostline look"
	for _, mode := range []wire.OutputMode{wire.OutputJSON, wire.OutputHuman} {
		var out, errOut bytes.Buffer
		c := &Request{Output: mode, Stdout: &out, Stderr: &errOut, Reply: wire.ReplyText, Verb: "look"}
		reply := f.Reply(c, status.ASCIIMarks)
		if reply.Code != 7 || reply.Err == nil || reply.Err.Code != wire.CodeDeviceFailure || reply.Err.Effect != wire.EffectNone || len(reply.Row) == 0 {
			t.Fatalf("%s: reply %+v", mode, reply)
		}
		if mode == wire.OutputJSON {
			var obj map[string]any
			if err := json.Unmarshal(out.Bytes(), &obj); err != nil || obj["ok"] != false || obj["cmd"] != "look" || obj["error"] != "not-found" ||
				obj["next"] != "frostline look" || obj["ms"] != 12.3 || obj["why"] != "x" || errOut.Len() != 0 {
				t.Fatalf("object %q (%v)", out.String(), err)
			}
		} else if out.Len() != 0 || errOut.String() != "x No label LOGIN.\n  Next:  frostline look\n" {
			t.Fatalf("lines %q / %q", out.String(), errOut.String())
		}
	}
}

func TestATypedCallerIsToldNothingOnTheStreams(t *testing.T) {
	t.Parallel()
	var out bytes.Buffer
	reply := Fail(ClassBusy, "busy").Reply(&Request{Output: wire.OutputJSON, Stdout: &out, Reply: wire.ReplyTyped}, status.ASCIIMarks)
	if out.Len() != 0 || reply.Err == nil || reply.Code != 4 {
		t.Fatalf("%q %+v", out.String(), reply)
	}
}

// A failure the pipeline prints (a handler's error) carries the public name and the next step as its data only where the code alone
// would not say them, and reads back as the same failure.
func TestAFailureTheHandlerReturnsRoundTripsThroughItsTypedError(t *testing.T) {
	t.Parallel()
	plain := FailCode(wire.CodeDeviceFailure, "the screen could not be read").Outcome()
	if plain.Code != 20 || plain.Err.Data != nil {
		t.Fatalf("a plain failure carries no data: %+v", plain.Err)
	}
	f := Fail(ClassTimeout, "late").WithText("read_state", "queued").WithInt("waited_ms", 4100)
	f.Next = "frostline status"
	out := f.Outcome()
	back := FailureOf("look", out.Err)
	if out.Code != 5 || back.Class != ClassTimeout || back.Next != "frostline status" || back.Text("read_state") != "queued" || back.Message != "late" {
		t.Fatalf("%+v -> %+v", out.Err, back)
	}
	named := RefusedFailure().Outcome()
	if named.Code != principal.RefusedExit || named.Err.Code != wire.CodeDenied || named.Err.Data != nil {
		t.Fatalf("a refused connection: %+v", named)
	}
	if Interrupted().Code != 130 {
		t.Fatal("an interrupted call exits 130")
	}
}

// A failure always names a class of the table, whoever built it: the object of a Failure with no class (a handler that forgot it) says
// failed, exit 1, and not nothing (the contract suite's "ok:false without an error class").
func TestAFailureWithNoClassIsAnsweredUnderFailed(t *testing.T) {
	f := &Failure{Message: "m"}
	obj := f.Object("tap")
	var name string
	if err := json.Unmarshal(obj["error"], &name); err != nil || name != string(ClassFailed) {
		t.Fatalf("error = %q (%v), want %q", name, err, ClassFailed)
	}
	if ExitFor(f.Class) != ExitFor(ClassFailed) {
		t.Fatalf("exit %d", ExitFor(f.Class))
	}
	for _, c := range Classes() {
		if c == "" {
			t.Fatal("the class table has an unnamed class")
		}
		if got := (&Failure{Class: c, Code: c.Code()}).Public(); got != string(c) {
			t.Errorf("class %s answers as %q", c, got)
		}
	}
}
