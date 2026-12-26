package observeverbs

import (
	"bytes"
	"context"
	"encoding/json"
	"os"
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
	o := &fakeObserver{exited: true, endedRecord: []byte(`{"abort_reason":"Fatal error: boom"}`), clock: &fakeClock{}}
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

// leavingObserver's app runs when it is asked the first time, and has ended when it is asked again.
type leavingObserver struct {
	*fakeObserver
	askedBefore bool
}

func (o *leavingObserver) AppExited(context.Context) (exited bool, record []byte) {
	exited, o.askedBefore = o.askedBefore, true
	return exited, o.endedRecord
}

// Each answer about an app that is gone says who ended it, in the words of one table (domain/observe/testdata/app-ends.json) that the tests
// of tap, of wait --for ready and of Python's status read too: `look` said of an app that Frostline had ended that it had exited, and the
// other commands said the truth.
func TestEveryReadSaysWhoEndedTheApp(t *testing.T) {
	t.Parallel()
	raw, err := os.ReadFile("../../../domain/observe/testdata/app-ends.json")
	if err != nil {
		t.Fatal(err)
	}
	var ends []struct {
		Name     string          `json:"name"`
		KilledBy string          `json:"killed_by"`
		Says     string          `json:"says"`
		Next     string          `json:"next"`
		Record   json.RawMessage `json:"record"`
	}
	if err := json.Unmarshal(raw, &ends); err != nil || len(ends) < 4 {
		t.Fatal(err, len(ends))
	}
	for _, end := range ends {
		answers := map[string]answer{}
		for _, verb := range []string{"look", "screenshot", "ui-tree"} {
			o := &fakeObserver{exited: true, endedRecord: end.Record, clock: &fakeClock{}}
			verbs := &Verbs{Open: func(context.Context, model.DeviceID) (ports.Observer, error) { return o, nil }, Clock: o.clock.Clock()}
			var out, errs bytes.Buffer
			call := &service.Request{Verb: wire.VerbName(verb), Stdout: &out, Stderr: &errs, Reply: wire.ReplyText, Output: wire.OutputJSON, Commit: func() error { return nil }}
			reply, gone := verbs.AppGone(t.Context(), call, verb)
			got := answer{stdout: out.String(), code: reply.Code}
			if err := json.Unmarshal(bytes.TrimSpace(out.Bytes()), &got.body); err != nil || !gone {
				t.Fatalf("%s of an app ended %s: %v %q", verb, end.Name, err, out.String())
			}
			answers[verb] = got
		}
		answers["wait --still"] = serve(t, &fakeObserver{exited: true, endedRecord: end.Record, clock: &fakeClock{}}, "wait-stable", `{"timeout":5}`)
		inside := &fakeObserver{clock: &fakeClock{}, frames: [][]uint32{tiles(1)}}
		inside.life.Finish(ports.AppEnd{PID: 41, Record: end.Record})
		answers["wait --still, inside it"] = serve(t, inside, "wait-stable", `{"timeout":5}`)
		behind := &leavingObserver{fakeObserver: &fakeObserver{endedRecord: end.Record, clock: &fakeClock{}, frames: [][]uint32{tiles(1)}}}
		answers["wait --still, at its end"] = serveOn(t, behind, behind.fakeObserver, "wait-stable", `{"timeout":5}`)
		device := appDevice()
		device.exited, device.exit = true, end.Record
		answers["device home"] = newRig(device).serve(t, "device home", `{}`)
		for verb, got := range answers {
			if message := got.str("message"); got.code != 6 || got.str("error") != "gone" || got.str("why") != "app-exited" || got.str("killed_by") != end.KilledBy ||
				!strings.Contains(message, end.Says) || end.KilledBy == "" && strings.Contains(message, "Frostline") || !strings.HasSuffix(got.str("next"), strings.TrimPrefix(end.Next, "frostline")) {
				t.Errorf("%s of an app ended %s: exit %d %s", verb, end.Name, got.code, got.stdout)
			}
		}
	}
}
