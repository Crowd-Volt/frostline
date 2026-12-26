package observeverbs

import (
	"bytes"
	"context"
	"encoding/json"
	"strings"
	"testing"
	"time"

	"frostline/api/wire"
	"frostline/domain/model"
	"frostline/domain/observe"
	"frostline/ports"
	"frostline/service"
)

func leftByItself() ports.AppEnd {
	return ports.AppEnd{PID: 41, Record: json.RawMessage(`{"pid":41,"exit_status":0,"verified":true}`)}
}

func crashed() ports.AppEnd {
	return ports.AppEnd{PID: 41, Record: json.RawMessage(`{"pid":41,"exit_signal":"SIGTRAP","verified":true}`)}
}

// endingObserver is a screen whose app ends at its read number ends (1: the first one), as that read then finds it: nobody answers.
type endingObserver struct {
	*fakeObserver
	end      ports.AppEnd
	ends     int
	replaced bool
}

func (o *endingObserver) Read(ctx context.Context, all bool) (ports.Screen, error) {
	if o.reads+1 < o.ends {
		return o.fakeObserver.Read(ctx, all)
	}
	if o.replaced {
		o.life.Finish(o.end)
		o.life.Restart()
		return ports.Screen{}, &ports.ReadError{Kind: ports.ReadStale}
	}
	o.life.Finish(o.end)
	if ctx.Err() == nil { // an app that is gone answers nobody: whoever still asks has the whole time of the read to wait
		if deadline, bounded := ctx.Deadline(); bounded {
			o.clock.now = deadline
		} else {
			o.clock.now = o.clock.now.Add(5 * time.Second)
		}
	}
	return ports.Screen{}, &ports.ReadError{Kind: ports.ReadTimedOut}
}

func (o *endingObserver) Search(ctx context.Context, _ uint32) (ports.Screen, error) {
	return o.Read(ctx, false)
}

// A wait and an expectation end with the app: they say that it ended, how, and what shows why. The class and the exit status are those
// of a wait whose time ran out (0.2.0's), and none of them says of a label that it is still on the screen.
func TestAWaitEndsWithTheApp(t *testing.T) {
	t.Parallel()
	const seen, before = 3, 1                 // the app ends at its third read, or had ended before the wait
	for name, tc := range map[string]struct { //nolint:govet // the order of a case
		verb, args, class, words string
		code                     int
		end                      ports.AppEnd
	}{
		"wait LABEL": {verb: "wait-for", args: `{"label":"Done","timeout":10}`, class: "timeout", code: 5, end: leftByItself(),
			words: "the app ended (exit status 0) after "},
		"wait LABEL, a crash": {verb: "wait-for", args: `{"label":"Done","timeout":10}`, class: "timeout", code: 5, end: crashed(),
			words: "the app ended (SIGTRAP) after "},
		"wait LABEL, nobody knows how yet": {verb: "wait-for", args: `{"label":"Done","timeout":10}`, class: "timeout", code: 5,
			end: ports.AppEnd{PID: 41}, words: "the app ended after "},
		"wait LABEL --gone": {verb: "wait-for", args: `{"label":"Home","gone":true,"timeout":10}`, class: "timeout", code: 5, end: leftByItself(),
			words: "nothing of it is on the screen any more, 'Home' neither"},
		"expect --visible": {verb: "expect", args: `{"visible":["Done"],"timeout":10}`, class: "expectation", code: 16, end: leftByItself(),
			words: "expected visible 'Done'; the app ended (exit status 0) after "},
		"expect --gone": {verb: "expect", args: `{"gone":["Home"],"timeout":10}`, class: "expectation", code: 16, end: leftByItself(),
			words: "expected gone 'Home'; the app ended (exit status 0) after "},
	} {
		for when, ends := range map[string]int{"while it waits": seen, "before it": before} {
			t.Run(name+", "+when, func(t *testing.T) {
				t.Parallel()
				o := &endingObserver{ends: ends, end: tc.end, fakeObserver: &fakeObserver{clock: &fakeClock{now: time.Unix(1000, 0)},
					screens: []ports.Screen{screenOf(on(1, "Home", 200, 300))}}}
				if ends == before {
					o.life.Finish(tc.end)
				}
				got := serveOn(t, o, o.fakeObserver, tc.verb, tc.args)
				if got.str("error") != tc.class || got.code != tc.code {
					t.Errorf("error %q, exit %d, want %q and %d as a wait whose time ran out", got.str("error"), got.code, tc.class, tc.code)
				}
				if took := o.clock.now.Sub(time.Unix(1000, 0)); took > 1500*time.Millisecond {
					t.Errorf("it took %v for an app that is gone", took)
				}
				message := got.str("message")
				words := tc.words
				if ends == before {
					words = strings.Replace(strings.TrimSuffix(words, " after "), "the app ended", "the app has ended", 1)
				}
				if !strings.Contains(message, words) || strings.Contains(got.stdout, "still on screen") {
					t.Errorf("message %q, want %q in it", message, words)
				}
				if got.str("next") != "frostline autopsy" || got.str("hint") == "" || got.str("why") != "app-exited" || !strings.Contains(string(got.body["app_exit"]), `"pid":41`) {
					t.Errorf("next %q, why %q, app_exit %s", got.str("next"), got.str("why"), got.body["app_exit"])
				}
				if last := got.list("last_visible"); (len(last) == 1 && last[0] == "Home") != (ends == seen) {
					t.Errorf("the last screen that was read: %q", last)
				}
				if open := o.life.Open(); open != 0 {
					t.Errorf("%d watches of the app left running", open)
				}
			})
		}
	}
}

// --change watches the display's record and reads nothing of the app; it ends with the app all the same.
func TestExpectChangeEndsWithTheApp(t *testing.T) {
	t.Parallel()
	o := &fakeObserver{clock: &fakeClock{now: time.Unix(1000, 0)}, screens: []ports.Screen{screenOf()}}
	o.life.Finish(leftByItself())
	got := serve(t, o, "expect", `{"change":true,"timeout":10}`)
	if got.str("error") != "expectation" || got.code != 16 || !strings.Contains(got.str("message"), "expected the screen changes; the app has ended (exit status 0)") ||
		o.clock.now.Sub(time.Unix(1000, 0)) > time.Second {
		t.Fatalf("after %v: %s", o.clock.now.Sub(time.Unix(1000, 0)), got.stdout)
	}
}

// --navigated reads the screen it starts from first. An app that had ended before answers that read as a read that ran out of time did,
// and one that ends later ends the expectation.
func TestExpectNavigatedEndsWithTheApp(t *testing.T) {
	t.Parallel()
	for name, tc := range map[string]struct {
		class, words string
		code, ends   int
	}{
		"it had ended":                        {class: "timeout", code: 5, ends: 1, words: "the app has ended (exit status 0)"},
		"it ends while the screen is watched": {class: "expectation", code: 16, ends: 3, words: "the app ended (exit status 0) after "},
	} {
		t.Run(name, func(t *testing.T) {
			t.Parallel()
			o := &endingObserver{ends: tc.ends, end: leftByItself(), fakeObserver: &fakeObserver{clock: &fakeClock{now: time.Unix(1000, 0)},
				screens: []ports.Screen{screenOf(on(1, "Home", 200, 300))}}}
			if tc.ends == 1 {
				o.life.Finish(leftByItself())
			}
			got := serveOn(t, o, o.fakeObserver, "expect", `{"navigated":true,"timeout":10}`)
			if got.str("error") != tc.class || got.code != tc.code || got.str("why") != "app-exited" ||
				!strings.Contains(got.str("message"), "expected another screen (navigated); "+tc.words) {
				t.Errorf("exit %d: %s", got.code, got.stdout)
			}
			if took := o.clock.now.Sub(time.Unix(1000, 0)); took > 1500*time.Millisecond {
				t.Errorf("it took %v for an app that is gone", took)
			}
		})
	}
}

// Another launch in the app's place is no end: the reads say what they always said of it.
func TestAWaitOverARestartAnswersAsItDid(t *testing.T) {
	t.Parallel()
	for verb, args := range map[string]string{"wait-for": `{"label":"Done","timeout":10}`, "expect": `{"visible":["Done"],"timeout":10}`} {
		o := &endingObserver{ends: 2, replaced: true, fakeObserver: &fakeObserver{clock: &fakeClock{now: time.Unix(1000, 0)},
			screens: []ports.Screen{screenOf(on(1, "Home", 200, 300))}}}
		got := serveOn(t, o, o.fakeObserver, verb, args)
		if got.str("error") != "stale-session" || got.body["app_exit"] != nil {
			t.Errorf("%s: %s", verb, got.stdout)
		}
	}
}

// A picture or a tree that was asked for in the moment the app ended answers gone, as one asked for a moment later does.
func TestAScreenReadThatTheAppsEndCutShortIsGone(t *testing.T) {
	t.Parallel()
	for name, tc := range map[string]struct {
		run  func(o *fakeObserver, ctx context.Context) service.Reply
		want string
		code int
	}{
		"it ends while it is read": {want: `"error":"gone"`, code: 6, run: func(o *fakeObserver, ctx context.Context) service.Reply {
			o.exited = true
			o.life.Finish(leftByItself())
			if ctx.Err() == nil {
				t.Error("the read was left waiting for an app that is gone")
			}
			return service.FailCode(wire.CodeDeadline, "the observation timed out").Outcome()
		}},
		"it had been read": {want: "", run: func(*fakeObserver, context.Context) service.Reply { return service.Reply{Started: true} }},
	} {
		t.Run(name, func(t *testing.T) {
			t.Parallel()
			o := &fakeObserver{clock: &fakeClock{}}
			verbs := &Verbs{Open: func(context.Context, model.DeviceID) (ports.Observer, error) { return o, nil }, Clock: o.clock.Clock()}
			var out, errs bytes.Buffer
			call := &service.Request{Verb: "look", Stdout: &out, Stderr: &errs, Reply: wire.ReplyText, Output: wire.OutputJSON, Commit: func() error { return nil }}
			native := verbs.ScreenRead("look", func(ctx context.Context, _ *service.Request) service.Reply { return tc.run(o, ctx) }, func(_ *service.Request, r service.Reply) service.Reply { return r })
			reply, err := native.Handle(t.Context(), call)
			if err != nil || reply.Code != tc.code || !strings.Contains(strings.ReplaceAll(out.String(), `": "`, `":"`), tc.want) {
				t.Fatalf("exit %d, %v: %s", reply.Code, err, out.String())
			}
		})
	}
}

// silentObserver is an app that ends while it is asked: at its first question of the kind at, and nobody answers that one.
type silentObserver struct {
	*fakeObserver
	at string
}

func (o *silentObserver) silence(ctx context.Context, at string) error {
	if at != o.at {
		return nil
	}
	defer time.AfterFunc(50*time.Millisecond, func() { o.life.Finish(leftByItself()) }).Stop()
	select {
	case <-ctx.Done():
	case <-time.After(4 * time.Second):
	}
	return &ports.ReadError{Kind: ports.ReadTimedOut}
}

func (o *silentObserver) Read(ctx context.Context, all bool) (ports.Screen, error) {
	if err := o.silence(ctx, "read"); err != nil {
		return ports.Screen{}, err
	}
	return o.fakeObserver.Read(ctx, all)
}

func (o *silentObserver) Search(ctx context.Context, _ uint32) (ports.Screen, error) {
	return o.Read(ctx, false)
}

func (o *silentObserver) AwaitPresent(ctx context.Context, _ uint64, wait time.Duration) error {
	if err := o.silence(ctx, "present"); err != nil {
		return err
	}
	time.Sleep(min(wait, 10*time.Millisecond))
	return nil
}

func (o *silentObserver) Tiles(ctx context.Context, whole bool) (observe.Hashes, observe.Grid, error) {
	if err := o.silence(ctx, "tiles"); err != nil {
		return observe.Hashes{}, observe.Grid{}, err
	}
	return o.fakeObserver.Tiles(ctx, whole)
}

// What a wait is held up in ends with the app, not only the wait's next look at it. This runs on the machine's clock: on the tests' own
// the deadline of every read is long past, and no read waits.
func TestWhatAWaitIsHeldUpInEndsWithTheApp(t *testing.T) {
	t.Parallel()
	for name, tc := range map[string]struct {
		verb, args, at string
		code           int
	}{
		"wait LABEL, its read":     {verb: "wait-for", args: `{"label":"Done","timeout":10}`, at: "read", code: 5},
		"expect --visible, a read": {verb: "expect", args: `{"visible":["Done"],"timeout":10}`, at: "read", code: 16},
		"expect --change":          {verb: "expect", args: `{"change":true,"timeout":10}`, at: "present", code: 16},
		"wait --still":             {verb: "wait-stable", args: `{"ms":1000,"timeout":10}`, at: "tiles", code: 6},
	} {
		t.Run(name, func(t *testing.T) {
			t.Parallel()
			o := &silentObserver{at: tc.at, fakeObserver: &fakeObserver{clock: &fakeClock{real: true}, screens: []ports.Screen{screenOf(on(1, "Home", 200, 300))}, frames: [][]uint32{{1}}}}
			began := time.Now()
			got := serveOn(t, o, o.fakeObserver, tc.verb, tc.args)
			if took := time.Since(began); took > 2*time.Second {
				t.Errorf("it took %v for an app that was gone after 50 ms", took)
			}
			if got.code != tc.code || got.str("why") != "app-exited" {
				t.Errorf("exit %d, want %d: %s", got.code, tc.code, got.stdout)
			}
		})
	}
}
