package parity

import (
	"bytes"
	"testing"
)

func TestReplayDetectsOneByteChange(t *testing.T) {
	want := Case{Result: Result{
		Stdout: []byte("{\"ok\":true,\"ms\":12.3}\n"),
	}}
	masks := []Mask{{
		Stream: "stdout", Pattern: `"ms":[0-9.]+`, Reason: "Wall duration depends on host load.",
	}}
	for _, test := range []struct {
		output string
		diffs  int
	}{
		{"{\"ok\":true,\"ms\":4.5}\n", 0},
		{"{\"ok\":true,\"ms\":4.5}\r", 1},
	} {
		diffs, err := Replay(&want, masks, func(call *Case) (*Result, error) {
			if len(call.Result.Stdout) != 0 {
				t.Fatal("dispatch received golden output")
			}
			return &Result{Stdout: []byte(test.output)}, nil
		})
		if err != nil || len(diffs) != test.diffs {
			t.Fatalf("Compare returned %v, %v for %q", diffs, err, test.output)
		}
	}
	if !bytes.Contains(want.Result.Stdout, []byte("12.3")) {
		t.Fatal("comparison modified golden output")
	}
}
