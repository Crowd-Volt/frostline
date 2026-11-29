package inputverbs

import (
	"bytes"
	"strings"
	"testing"

	"frostline/api/wire"
	"frostline/service"
)

// A member's input on their default device with nothing ever started there is told no app is running, in the CLI's words
// (REVIEW-1764 S3); the scope stage asks the verb for the answer (Native.NothingRunning).
func TestAnInputWithNothingUpSaysNoAppIsRunning(t *testing.T) {
	t.Parallel()
	for _, verb := range []string{"key", "swipe", "type", "back"} {
		var stdout bytes.Buffer
		out := nothingRunning(&service.Request{Verb: wire.VerbName(verb), Device: "alice", Reply: wire.ReplyText, Output: wire.OutputJSON, Stdout: &stdout})
		for _, part := range []string{`"ok":false`, `"cmd":"` + verb + `"`, `"error":"no-session"`, `"why":"never-started"`,
			`"message":"no app is running: nothing has been started on device alice"`,
			`"next":"frostline --device alice up NAME   (frostline apps lists the names)"`} {
			if !strings.Contains(stdout.String(), part) {
				t.Errorf("%s: reply lacks %s: %s", verb, part, stdout.String())
			}
		}
		if out.Code == 0 || out.Err == nil || out.Err.Effect != wire.EffectNone {
			t.Errorf("%s: outcome %+v %+v", verb, out, out.Err)
		}
	}
}
