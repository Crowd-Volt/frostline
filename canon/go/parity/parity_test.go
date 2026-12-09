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

func TestJSONMaskComparesStdoutAsJSON(t *testing.T) {
	masks := []Mask{{Stream: "json", Pattern: "json", Reason: "a native verb"}}
	same := func(a, b string) bool {
		t.Helper()
		diffs, err := Compare(&Result{Stdout: []byte(a)}, &Result{Stdout: []byte(b)}, masks)
		if err != nil {
			t.Fatal(err)
		}
		return len(diffs) == 0
	}
	if !same(`{"b": 1, "a": [true, 0.0]}`, `{"a":[true,0.0],"b":1}`) {
		t.Error("key order and spacing must not count")
	}
	if same(`{"a": 1}`, `{"a": 2}`) || same(`{"a": 1}`, `{"a": 1, "b": null}`) || same(`{"a": "x"}`, `{"a": "y"}`) {
		t.Error("a different value or key must count")
	}
	if same("Screen: 3 labels\n", "Screen: 3 labels") {
		t.Error("text is compared as bytes")
	}
	if !same("Screen: 3 labels\n", "Screen: 3 labels\n") {
		t.Error("equal text must match")
	}
	if same(`{"a": 1} trailing`, `{"a": 1}`) {
		t.Error("JSON with trailing data is text, not JSON")
	}
	// Without the mask, spacing is a difference.
	if diffs, _ := Compare(&Result{Stdout: []byte(`{"a": 1}`)}, &Result{Stdout: []byte(`{"a":1}`)}, nil); len(diffs) == 0 {
		t.Error("an unmasked stream is compared as bytes")
	}
	if _, err := Compare(&Result{}, &Result{}, []Mask{{Stream: "json", Pattern: "json"}}); err == nil {
		t.Error("a mask needs a reason")
	}
}

func TestJSONDropMaskIgnoresNamedTopLevelFieldsOnly(t *testing.T) {
	masks := []Mask{{Stream: "json-drop", Pattern: "ms,run_ms", Reason: "timings vary"}}
	compare := func(a, b string) bool {
		t.Helper()
		diffs, err := Compare(&Result{Stdout: []byte(a)}, &Result{Stdout: []byte(b)}, masks)
		if err != nil {
			t.Fatal(err)
		}
		return len(diffs) == 0
	}
	if !compare(`{"ok": true, "ms": 5, "run_ms": 1.5, "n": 2}`, `{"n":2,"ok":true,"ms":900}`) {
		t.Error("the named fields, the key order and the spacing must not count")
	}
	if compare(`{"ok": true, "n": 2}`, `{"ok": true, "n": 3}`) {
		t.Error("another field must still count")
	}
	if compare(`{"nested": {"ms": 1}}`, `{"nested": {"ms": 2}}`) {
		t.Error("only top-level fields are dropped")
	}
	if compare(`{"ok": true}`, `{"ok": true, "extra": 1}`) {
		t.Error("a field that is not named must still count when it appears")
	}
	if !compare("plain text", "plain text") || compare("plain text", "other text") {
		t.Error("text is compared as bytes")
	}
	if _, err := Compare(&Result{}, &Result{}, []Mask{{Stream: "json-drop", Pattern: "ms"}}); err == nil {
		t.Error("a mask needs a reason")
	}
}

func TestFileNameMaskComparesNamesWithTheirTimesMasked(t *testing.T) {
	masks := []Mask{{Stream: "file-name", Pattern: `-[0-9]{6}-`, Reason: "the name carries the time of day"}}
	artifact := Artifact{Size: 3, SHA256: "aa"}
	want := &Result{Files: map[string]Artifact{"expect-145812-missing.png": artifact}}
	got := &Result{Files: map[string]Artifact{"expect-153621-missing.png": artifact}}
	if diffs, err := Compare(want, got, masks); err != nil || len(diffs) != 0 {
		t.Fatalf("the same file under a different time: %v, %v", diffs, err)
	}
	other := &Result{Files: map[string]Artifact{"expect-153621-missing.png": {Size: 3, SHA256: "bb"}}}
	if diffs, _ := Compare(want, other, masks); len(diffs) == 0 {
		t.Error("different bytes under a masked name must still count")
	}
	renamed := &Result{Files: map[string]Artifact{"expect-153621-other.png": artifact}}
	if diffs, _ := Compare(want, renamed, masks); len(diffs) == 0 {
		t.Error("a different name outside the masked part must still count")
	}
	if diffs, _ := Compare(want, got, nil); len(diffs) == 0 {
		t.Error("without the mask the names differ")
	}
	if _, err := Compare(want, got, []Mask{{Stream: "file-name", Pattern: "x*", Reason: "empty match"}}); err == nil {
		t.Error("a pattern that matches empty text is refused")
	}
	if _, err := Compare(want, got, []Mask{{Stream: "file-name", Pattern: "x"}}); err == nil {
		t.Error("a mask needs a reason")
	}
	two := &Result{Files: map[string]Artifact{"expect-111111-missing.png": artifact, "expect-222222-missing.png": artifact}}
	if diffs, _ := Compare(two, got, masks); len(diffs) == 0 {
		t.Error("two files that mask to one name must not be taken for one")
	}
	if diffs, _ := Compare(two, &Result{Files: map[string]Artifact{"expect-333333-missing.png": artifact, "expect-444444-missing.png": artifact}}, masks); len(diffs) != 0 {
		t.Errorf("the same two files under other times: %v", diffs)
	}
}

func TestFilePresenceMaskComparesNameButNotBytes(t *testing.T) {
	masks := []Mask{{Stream: "file-presence", Pattern: `\.tree\.json$`, Reason: "the saved tree carries the status-bar clock"}}
	want := &Result{Files: map[string]Artifact{"a.tree.json": {Size: 3, SHA256: "aa"}, "a.png": {Size: 1, SHA256: "pp"}}}
	same := &Result{Files: map[string]Artifact{"a.tree.json": {Size: 4, SHA256: "bb"}, "a.png": {Size: 1, SHA256: "pp"}}}
	if diffs, err := Compare(want, same, masks); err != nil || len(diffs) != 0 {
		t.Fatalf("a changed tree file under the mask: %v, %v", diffs, err)
	}
	if diffs, _ := Compare(want, same, nil); len(diffs) == 0 {
		t.Error("without the mask the bytes differ")
	}
	missing := &Result{Files: map[string]Artifact{"a.png": {Size: 1, SHA256: "pp"}}}
	if diffs, _ := Compare(want, missing, masks); len(diffs) == 0 {
		t.Error("a missing file must still count")
	}
	extra := &Result{Files: map[string]Artifact{"a.tree.json": {}, "a.png": {Size: 1, SHA256: "pp"}, "b.tree.json": {}}}
	if diffs, _ := Compare(want, extra, masks); len(diffs) == 0 {
		t.Error("an extra file must still count")
	}
	other := &Result{Files: map[string]Artifact{"a.tree.json": {}, "a.png": {Size: 1, SHA256: "xx"}}}
	if diffs, _ := Compare(want, other, masks); len(diffs) == 0 {
		t.Error("a file outside the pattern is still compared by bytes")
	}
	if _, err := Compare(want, same, []Mask{{Stream: "file-presence", Pattern: `\.tree\.json$`}}); err == nil {
		t.Error("a mask needs a reason")
	}
	if _, err := Compare(want, same, []Mask{{Stream: "file-presence", Pattern: "x*", Reason: "r"}}); err == nil {
		t.Error("a pattern that matches empty text is refused")
	}
}

// review of #1447: the json mask is spacing and key order only. 1 and 1.0 are different values to a Python caller, an integer
// above 2^53 must stay exact, and a reply that is not strict JSON (a duplicate key) is compared as the bytes it is.
func TestJSONMaskKeepsNumbersAndDuplicateKeysApart(t *testing.T) {
	masks := []Mask{{Stream: "json", Pattern: "json", Reason: "a native verb"}}
	same := func(a, b string) bool {
		t.Helper()
		diffs, err := Compare(&Result{Stdout: []byte(a)}, &Result{Stdout: []byte(b)}, masks)
		if err != nil {
			t.Fatal(err)
		}
		return len(diffs) == 0
	}
	if !same(`{"b": 1, "a": [1.5, "x"]}`, `{"a":[1.5,"x"],"b":1}`) {
		t.Error("spacing and key order must not count")
	}
	if same(`{"n": 1}`, `{"n": 1.0}`) {
		t.Error("1 and 1.0 are different values")
	}
	if same(`{"n": 9007199254740993}`, `{"n": 9007199254740992}`) {
		t.Error("an integer above 2^53 must stay exact")
	}
	if same(`{"n": 1, "n": 2}`, `{"n": 2}`) {
		t.Error("a duplicate key must not be resolved last-wins")
	}
	if !same(`{"n": 1, "n": 2}`, `{"n": 1, "n": 2}`) {
		t.Error("identical bytes are identical")
	}
}
