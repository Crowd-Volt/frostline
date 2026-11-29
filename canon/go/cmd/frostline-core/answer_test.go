package main

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"strings"
	"sync"
	"sync/atomic"
	"testing"

	"frostline/api/wire"
	"frostline/service"
	"frostline/service/journal"
	inputverbs "frostline/service/verbs/input"
)

// answerFrom is the one JSON object a caller hears on stdout, and why it is not one.
func answerFrom(r *reply) (map[string]any, string) {
	text := strings.TrimSpace(r.out)
	if text == "" {
		return nil, "nothing on stdout"
	}
	if strings.Contains(text, "\n") {
		return nil, fmt.Sprintf("more than one line on stdout: %q", text)
	}
	var answer map[string]any
	if err := json.Unmarshal([]byte(text), &answer); err != nil {
		return nil, fmt.Sprintf("stdout is not one JSON object: %q", text)
	}
	return answer, ""
}

// judgeAnswer is canon/valtools/common/contract_suite.py judge_answer for a failed call: a documented exit status, ok:false, an error
// class and a message, and the command it answers.
func judgeAnswer(r *reply, verb string) string {
	answer, why := answerFrom(r)
	switch {
	case why != "":
		return why
	case r.exit == nil || r.exit.Code == 0:
		return fmt.Sprintf("exit %+v on a failure", r.exit)
	case answer["ok"] != false:
		return fmt.Sprintf("ok is %v", answer["ok"])
	case answer["cmd"] != verb:
		return fmt.Sprintf("cmd is %v", answer["cmd"])
	}
	if class, _ := answer["error"].(string); class == "" {
		return fmt.Sprintf("no error class: %v", answer)
	}
	if message, _ := answer["message"].(string); strings.TrimSpace(message) == "" {
		return fmt.Sprintf("no message: %v", answer)
	}
	return ""
}

// Every failure a registered verb can end with is answered by the pipeline with one JSON object on stdout, whatever the verb did
// before it failed: a reply that carries an error and printed nothing, an error the handler returned (a *wire.Error or not),
// a panic, an exit status with no reply, and a handler that did print its own answer (the pipeline adds none beside it).
// Canary 56a66b4e9: back, key, swipe and type exited 3 with an empty stdout when the session changed under them.
func TestEveryNativeAnswersEveryFailurePath(t *testing.T) {
	t.Parallel()
	registry := productionNatives(t)
	// failing is how the stub handler ends the call in hand: the reply it returns, the error, or a panic.
	type failing struct { //nolint:govet // read order
		name   string
		err    error
		reply  service.Reply
		panics bool
	}
	var current atomic.Pointer[failing]
	paths := []failing{
		{name: "a session-class reply that printed nothing",
			reply: service.Reply{Code: 3, Err: &wire.Error{Code: wire.CodeStaleSession, Message: "session is stale", Effect: wire.EffectNone}}},
		{name: "a no-session reply that printed nothing",
			reply: service.Reply{Code: 3, Err: &wire.Error{Code: wire.CodeNoSession, Message: "no current device session"}}},
		{name: "a wire error returned", err: &wire.Error{Code: wire.CodeBusy, Message: "the device is busy", Effect: wire.EffectNone}},
		{name: "an error returned", err: errors.New("secret detail at /var/lib/frostline")},
		{name: "a panic", panics: true},
		{name: "an exit status and no reply", reply: service.Reply{Code: 125, Started: true}},
		{name: "a typed error and a zero exit", reply: service.Reply{Err: &wire.Error{Code: wire.CodeDeviceFailure, Message: "it failed"}}},
	}
	sock, _, _ := walkBox(t, stubbed(registry, func(context.Context, *service.Request) (service.Reply, error) {
		how := current.Load()
		if how.panics {
			panic("boom")
		}
		return how.reply, how.err
	}))
	for i := range paths {
		current.Store(&paths[i])
		name := paths[i].name
		for _, native := range registry.Verbs() {
			r := callNative(t, sock, native.Name)
			if r.exit == nil || r.exit.Error == nil && r.exit.Code == 0 {
				t.Errorf("%s, %s: exit %+v", native.Name, name, r.exit)
				continue
			}
			if problem := judgeAnswer(&r, native.Name); problem != "" {
				t.Errorf("%s, %s: %s (exit %d, stderr %q)", native.Name, name, problem, r.exit.Code, r.errText)
			}
			if strings.Contains(r.out+r.errText, "secret detail") {
				t.Errorf("%s, %s: the cause reached the caller: %q", native.Name, name, r.out)
			}
		}
	}
}

// A handler that printed its own answer before it failed is the answer: the pipeline writes none beside it.
func TestTheAnswerOfAHandlerIsTheOnlyOne(t *testing.T) {
	t.Parallel()
	registry := productionNatives(t)
	sock, _, _ := walkBox(t, stubbed(registry, func(_ context.Context, req *service.Request) (service.Reply, error) {
		_, _ = fmt.Fprintf(req.Stdout, `{"ok":false,"cmd":%q,"error":"not-navigated","message":"its own words"}`+"\n", req.Verb)
		return service.Reply{Code: 15, Err: &wire.Error{Code: wire.CodeDeviceFailure, Message: "its own words"}}, nil
	}))
	for _, native := range registry.Verbs() {
		r := callNative(t, sock, native.Name)
		if problem := judgeAnswer(&r, native.Name); problem != "" {
			t.Errorf("%s: %s", native.Name, problem)
			continue
		}
		if answer, _ := answerFrom(&r); answer["message"] != "its own words" || answer["error"] != "not-navigated" {
			t.Errorf("%s: the handler's own answer was replaced: %q", native.Name, r.out)
		}
	}
}

// The answer is written once, to the caller's stdout, and a call that answered in full and exited 0 gets nothing added.
func TestASuccessfulCallIsNotAnswered(t *testing.T) {
	t.Parallel()
	registry := productionNatives(t)
	sock, _, _ := walkBox(t, stubbed(registry, func(context.Context, *service.Request) (service.Reply, error) {
		return service.Reply{Started: true}, nil
	}))
	for _, native := range registry.Verbs() {
		if r := callNative(t, sock, native.Name); r.exit == nil || r.exit.Code != 0 || r.out != "" {
			t.Errorf("%s: exit %+v, stdout %q", native.Name, r.exit, r.out)
		}
	}
}

// sessionChanges is a device whose session goes down, comes back and changes under a call: what `down`, `up` and `relaunch` of
// another case do to the input verbs of this one.
type sessionChanges struct {
	generation atomic.Uint64
}

// open is the input verbs' target: the session record said one thing when the call read it, and the control socket another.
func (s *sessionChanges) open(ctx context.Context, call *service.Request) (inputverbs.Device, error) {
	read := s.generation.Load()
	if err := ctx.Err(); err != nil {
		return inputverbs.Device{}, fmt.Errorf("open: %w", err)
	}
	switch {
	case read%3 == 0:
		return inputverbs.Device{}, &inputverbs.TapNoSession{Device: "d1"} // down: never started or stopped
	case s.generation.Load() != read || read%3 == 1:
		return inputverbs.Device{}, journal.Stale() // relaunched while the call connected
	}
	return inputverbs.Device{}, errors.New("the control socket is not there yet") // up, but not ready
}

// A session that changes while input verbs run never leaves a call without its answer. This is the canary's live phase: five
// workers call back, key, swipe and type while other cases relaunch, stop and start the device.
func TestInputVerbsAnswerWhileTheSessionChanges(t *testing.T) {
	t.Parallel()
	device := &sessionChanges{}
	cat := catalog()
	input := inputverbs.New(nil, device.open, nil, nil)
	natives, err := service.NewNatives(input.Natives(cat, nil)...)
	if err != nil {
		t.Fatal(err)
	}
	names := natives.Names()
	if len(names) < 4 {
		t.Fatalf("the input verbs the manifest serves: %v", names)
	}
	sock, _, _ := walkBox(t, natives)
	stop := make(chan struct{})
	var changing sync.WaitGroup
	changing.Add(1)
	go func() {
		defer changing.Done()
		for {
			select {
			case <-stop:
				return
			default:
				device.generation.Add(1)
			}
		}
	}()
	var failed sync.Map
	var workers sync.WaitGroup
	for worker := range 5 {
		workers.Add(1)
		go func() {
			defer workers.Done()
			for i := range 24 {
				name := names[(worker+i)%len(names)]
				r := callNative(t, sock, name)
				if problem := judgeAnswer(&r, name); problem != "" {
					failed.Store(fmt.Sprintf("%s #%d", name, i), fmt.Sprintf("%s (exit %v)", problem, r.exit))
				}
			}
		}()
	}
	workers.Wait()
	close(stop)
	changing.Wait()
	failed.Range(func(call, problem any) bool {
		t.Errorf("%v: %v", call, problem)
		return true
	})
}

// A caller I/O step that fails (the screenshot's publication, an input's staging) answers on stdout with its class and the cause, and
// exits 125: canary t4387 saw `screenshot PATH --native --scale 3` exit 125 with nothing on stdout and no file.
func TestACallerIOFailureIsAnswered(t *testing.T) {
	t.Parallel()
	registry := productionNatives(t)
	sock, _, _ := walkBox(t, stubbed(registry, func(_ context.Context, req *service.Request) (service.Reply, error) {
		return artifactFailure(req, req.Verb == "screenshot", errors.New("stream closed")), nil
	}))
	for name, class := range map[string]string{"screenshot": "publication", "add": "stage"} {
		r := callNative(t, sock, name)
		answer, why := answerFrom(&r)
		if why != "" || r.exit == nil || r.exit.Code != 125 || answer["ok"] != false || answer["cmd"] != name || answer["error"] != class ||
			!strings.Contains(fmt.Sprint(answer["message"]), "caller I/O failed: stream closed") {
			t.Errorf("%s: %s, exit %+v, answer %v", name, why, r.exit, answer)
		}
	}
}

// A call the service refuses before any handler runs (an unknown command, --solo, a name that is no device) is answered like the
// handlers' failures: one JSON object on stdout in JSON mode, the sentence on stderr otherwise.
func TestARefusalBeforeTheHandlerIsAnswered(t *testing.T) {
	t.Parallel()
	registry := productionNatives(t)
	sock, _, _ := walkBox(t, stubbed(registry, func(context.Context, *service.Request) (service.Reply, error) { return service.Reply{}, nil }))
	solo := call("tap", "", `{"x":10,"y":20}`, nil)
	solo.Solo = true
	badName := call("tap", "auto", `{"x":10,"y":20}`, nil)
	for name, c := range map[string]wire.Call{"unknown command": call("nosuchverb", "d1", `{}`, nil), "--solo": solo, "a bad device name": badName} {
		r := roundTrip(t, sock, c)
		if problem := judgeAnswer(&r, string(c.Verb)); problem != "" || r.exit.Code != 2 {
			t.Errorf("%s: %s (exit %+v, stdout %q, stderr %q)", name, problem, r.exit, r.out, r.errText)
		}
		c.Output = wire.OutputHuman
		if human := roundTrip(t, sock, c); human.out != "" || !strings.HasPrefix(human.errText, "frostline: ") {
			t.Errorf("%s, human: stdout %q, stderr %q", name, human.out, human.errText)
		}
	}
}
