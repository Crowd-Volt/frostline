package inputverbs

import (
	"errors"
	"strings"
	"testing"
)

func TestGestureBounds(t *testing.T) {
	t.Parallel()
	valid := `[[[0,10,10],[600000,20,20]]]`
	if err := validateGesture([]byte(valid)); err != nil {
		t.Fatal(err)
	}
	for _, input := range []string{
		`[[[0,10,10],[1e9,20,20]]]`,
		`[[[0,Infinity,10],[30,20,20]]]`,
		`[[[0,1e500,10],[30,20,20]]]`,
		`[[[0,null,10],[30,20,20]]]`,
		`[[[2,10,10],[1,20,20]]]`,
		`{"frame_ms":1,"fingers":[[[0,1,2],[10,1,2]]]}`,
		`{"frame_ms":1001,"fingers":[[[0,1,2],[10,1,2]]]}`,
		`[[[0,1,2]]]`,
		"[" + strings.Repeat("[[0,1,2],[1,1,2]],", 5) + "[[0,1,2],[1,1,2]]]",
		"[[" + strings.Repeat("[0,1,2],", maxFingerSamples) + "[1,1,2]]]",
	} {
		if err := validateGesture([]byte(input)); !errors.Is(err, errGesture) {
			t.Fatalf("invalid %d-byte gesture accepted: %v", len(input), err)
		}
	}
}
