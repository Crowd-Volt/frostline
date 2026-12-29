package service

import (
	"encoding/json"
	"testing"

	"frostline/domain/nextstep"
	"frostline/domain/status"
)

// TestEveryFailedBodySaysWhy pins that a failure printing its own body always carries a message: the body's own when it has
// one, else the failure's (canary b29b0da07: `type --via hid` printed a verify answer with its check and no message, which the
// error contract refuses).
func TestEveryFailedBodySaysWhy(t *testing.T) {
	t.Parallel()
	cases := []struct {
		name, body, message, want string
	}{
		{"missing", `{"ok":false,"error":"verify","check":"echo: x"}`, "echo: x", `{"ok":false,"error":"verify","check":"echo: x","message":"echo: x"}`},
		{"blank", `{"error":"verify","message":" "}`, "the field does not hold the text", `{"error":"verify","message":"the field does not hold the text"}`},
		{"own", `{"error":"verify","message":"its own"}`, "other", `{"error":"verify","message":"its own"}`},
		{"empty object", `{}`, "why", `{"message":"why"}`},
		{"no message to give", `{"error":"verify"}`, "", `{"error":"verify"}`},
		{"not an object", `[1]`, "why", `[1]`},
	}
	for _, c := range cases {
		f := Fail(ClassVerify, c.message)
		f.Body = json.RawMessage(c.body)
		if got := string(f.Printed("type")); got != c.want {
			t.Errorf("%s: printed %s, want %s", c.name, got, c.want)
		}
	}
}

func TestAFailureBeginsWithACapitalButForApplesNames(t *testing.T) {
	t.Parallel()
	for in, want := range map[string]string{"iOS 27.2 is not set up": "x iOS 27.2 is not set up.", "no app": "x No app.", "a": "x A."} {
		if got := FailureLines(status.Marks{Fail: "x"}, in, "", nextstep.Said{}); len(got) != 1 || got[0] != want {
			t.Fatalf("%q: %q", in, got)
		}
	}
}
