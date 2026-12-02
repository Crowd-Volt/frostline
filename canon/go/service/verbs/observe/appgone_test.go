package observeverbs

import (
	"bytes"
	"context"
	"strings"
	"testing"

	"frostline/api/wire"
	"frostline/domain/model"
	"frostline/ports"
	"frostline/service"
)

// look, screenshot and ui-tree of a device whose app has exited answer gone at once: waiting on the app's observer or for a
// frame could only time out.
func TestAScreenReadOfAnExitedAppIsGoneAtOnce(t *testing.T) {
	t.Parallel()
	o := &fakeObserver{exited: true, clock: &fakeClock{}}
	verbs := &Verbs{Open: func(context.Context, model.DeviceID) (ports.Observer, error) { return o, nil }, Clock: o.clock.Clock()}
	var out, errs bytes.Buffer
	call := &service.Request{Verb: "screenshot", Stdout: &out, Stderr: &errs, Reply: wire.ReplyText, Output: wire.OutputJSON,
		Commit: func() error { return nil }}
	reply, gone := verbs.AppGone(t.Context(), call, "screenshot")
	if !gone || reply.Code != 6 || !strings.Contains(out.String(), `"error": "gone"`) && !strings.Contains(out.String(), `"error":"gone"`) ||
		!strings.Contains(out.String(), "frostline relaunch") || o.reads != 0 {
		t.Fatalf("gone=%v code=%d %s", gone, reply.Code, out.String())
	}
	o.exited = false
	if _, gone = verbs.AppGone(t.Context(), call, "screenshot"); gone {
		t.Fatal("a running app read as gone")
	}
}
