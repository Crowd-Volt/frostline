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
	call := &service.Request{Verb: "look", Stdout: &out, Stderr: &errs, Reply: wire.ReplyText, Output: wire.OutputJSON,
		Commit: func() error { return nil }}
	reply, gone := verbs.AppGone(t.Context(), call, "look")
	if !gone || reply.Code != 6 || !strings.Contains(out.String(), `"error": "gone"`) && !strings.Contains(out.String(), `"error":"gone"`) ||
		!strings.Contains(out.String(), "frostline relaunch") || o.reads != 0 {
		t.Fatalf("gone=%v code=%d %s", gone, reply.Code, out.String())
	}
	o.exited = false
	if _, gone = verbs.AppGone(t.Context(), call, "look"); gone {
		t.Fatal("a running app read as gone")
	}
}

// density-5: a read that met an aborted app names the abort's reason the supervisor recorded, as Python's app_gone does.
func TestAScreenReadOfAnAbortedAppNamesTheAbort(t *testing.T) {
	t.Parallel()
	o := &fakeObserver{exited: true, abortReason: "Fatal error: boom", clock: &fakeClock{}}
	verbs := &Verbs{Open: func(context.Context, model.DeviceID) (ports.Observer, error) { return o, nil }, Clock: o.clock.Clock()}
	var out, errs bytes.Buffer
	call := &service.Request{Verb: "look", Stdout: &out, Stderr: &errs, Reply: wire.ReplyText, Output: wire.OutputJSON,
		Commit: func() error { return nil }}
	if _, gone := verbs.AppGone(t.Context(), call, "look"); !gone ||
		!strings.Contains(out.String(), `the app exited while the session stayed up: its log says it aborted: \"Fatal error: boom\"`) ||
		!strings.Contains(out.String(), `"abort_reason"`) {
		t.Fatalf("gone=%v %s", gone, out.String())
	}
}
