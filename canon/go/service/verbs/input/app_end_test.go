package inputverbs

import (
	"encoding/json"
	"slices"
	"strings"
	"testing"

	"frostline/domain/model"
	"frostline/domain/nextstep"
	"frostline/ports"
	"frostline/ports/fake"
)

// endedReply is what a reply, or a later call's previous_input, says of an input that ended the app.
type endedReply struct { //nolint:govet // read order
	OK         *bool           `json:"ok"`
	Settled    *bool           `json:"settled"`
	SettleNote string          `json:"settle_note"`
	AppExit    json.RawMessage `json:"app_exit"`
	nextstep.Said
	Effect struct { //nolint:govet // read order
		Note          string `json:"note"`
		ScreenChanged bool   `json:"screen_changed"`
		TreeChanged   *bool  `json:"tree_changed"`
	} `json:"effect"`
}

// A tap can end the app it was sent to. Its answer stays the answer of a tap that landed (exit 0, ok); it says that the app ended and
// how, and neither it nor the watch it leaves behind goes on with a screen that nobody draws.
func TestATapThatEndsTheAppSaysSoAtOnce(t *testing.T) {
	screen := screenOf(map[string]float64{"Leave now": 500})
	exits := ports.AppEnd{PID: 41, Record: json.RawMessage(`{"pid":41,"exit_status":0,"verified":true}`)}
	for name, tc := range map[string]struct { //nolint:govet // the order of a case
		end    ports.AppEnd
		words  string
		extra  []string
		last   int // the sample at which the app is found gone
		read   int // or the read of its screen in which it ends
		after  int // or the sample right after which it ends
		moving int // the samples before it that show movement
		tail   bool
	}{
		"before its first effect":       {end: exits, words: "the app ended (exit status 0)", last: 2},
		"with its first effect":         {end: exits, words: "the app ended (exit status 0)", after: 2, moving: 2},
		"after it, in the background":   {end: exits, words: "the app ended (exit status 0)", last: 4, moving: 3, tail: true},
		"a crash":                       {end: ports.AppEnd{PID: 41, Record: json.RawMessage(`{"pid":41,"exit_signal":"SIGTRAP"}`)}, words: "the app ended (SIGTRAP)", last: 2},
		"nobody knows how yet":          {end: ports.AppEnd{PID: 41}, words: "the app ended", last: 2},
		"--settle":                      {end: exits, words: "the app ended (exit status 0)", last: 5, moving: 3, extra: []string{"--settle"}},
		"while its last screen is read": {end: exits, words: "the app ended (exit status 0)", read: 2, moving: 3, extra: []string{"--settle"}},
	} {
		t.Run(name, func(t *testing.T) {
			life := &fake.AppLife{}
			show := stillAfter(tc.moving)
			run := (&waitingRun{before: screen, after: screen, track: true, extra: tc.extra, life: life, show: func(sample int) model.Evidence {
				if sample == tc.last {
					life.Finish(tc.end)
				}
				return show(sample)
			}, onRead: func(n int) {
				if n == tc.read {
					life.Finish(tc.end)
				}
			}, shown: func(sample int) {
				if sample == tc.after {
					life.Finish(tc.end)
				}
			}}).run(t)
			var got endedReply
			if err := json.Unmarshal([]byte(run.stdout), &got); err != nil || run.reply.Code != 0 || got.OK == nil || !*got.OK {
				t.Fatalf("a tap that landed: %v %+v %s", err, run.reply, run.stdout)
			}
			if tc.tail {
				if len(run.tails) != 1 || got.AppExit != nil {
					t.Fatalf("the answer at the first effect: %d tails, %s", len(run.tails), run.stdout)
				}
				tail := run.tails[0](t.Context())
				if tail == nil {
					t.Fatal("the watch behind the tap found nothing to say")
				}
				got = endedReply{}
				if err := json.Unmarshal(tail.JSON, &got); err != nil || !strings.Contains(tail.Line, ": "+tc.words+"\n  Next:  frostline --device d1 autopsy\n") {
					t.Fatalf("%v %s %q", err, tail.JSON, tail.Line)
				}
			}
			if got.SettleNote != tc.words || got.Next != "frostline --device d1 autopsy" || got.Hint == "" || len(got.Or) != 2 || got.Effect.Note != tc.words || got.Settled == nil || *got.Settled ||
				got.Effect.TreeChanged != nil || !strings.Contains(string(got.AppExit), `"pid":41`) {
				t.Errorf("what it says of the end: %+v", got)
			}
			if took := run.clock.Now(); took > 500e6 { // one unanswered question to it is 550 ms
				t.Errorf("%d ms for an app that was gone", took/1e6)
			}
			if open := life.Open(); open != 0 {
				t.Errorf("%d watches of the app left running", open)
			}
		})
	}
}

// A person reads it under the tap's line.
func TestATapThatEndsTheAppTellsAPerson(t *testing.T) {
	life := &fake.AppLife{}
	run := (&waitingRun{before: screenOf(nil), after: screenOf(nil), track: true, text: true, life: life, show: func(sample int) model.Evidence {
		life.Finish(ports.AppEnd{PID: 41, Record: json.RawMessage(`{"pid":41,"exit_status":3}`)})
		return stillAfter(0)(sample)
	}}).run(t)
	if want := "✓ tap 200 500\n  The app ended (exit status 3)\n  Next:  frostline --device d1 autopsy\n  Or:  "; !strings.HasPrefix(run.stdout, want) {
		t.Fatalf("%q, want %q", run.stdout, want)
	}
}

// An app that is only slow, or runs on, has its watch for as long as ever.
func TestAnAppThatRunsOnIsWatchedAsBefore(t *testing.T) {
	screen := screenOf(map[string]float64{"Plain": 500})
	with := (&waitingRun{before: screen, after: screen, show: drawsLate(9, 3), life: &fake.AppLife{}}).run(t)
	without := (&waitingRun{before: screen, after: screen, show: drawsLate(9, 3)}).run(t)
	slices.Sort(with.log) // the tree and the first look at the picture are read side by side: which comes first is chance
	slices.Sort(without.log)
	if a, b := with.clock.Now(), without.clock.Now(); a != b || !slices.Equal(with.log, without.log) {
		t.Fatalf("%d ns against %d ns\n%v\n%v", a, b, with.log, without.log)
	}
}

// --strict fails an input that changed nothing. One whose change was read before the app ended did change something.
func TestAnInputThatEndsTheAppKeepsTheChangeThatWasRead(t *testing.T) {
	yes, no := true, false
	for _, tc := range []struct {
		tree *bool
		kept bool
	}{{tree: &yes, kept: true}, {tree: &no}, {}} {
		w := &Watched{Effect: &tapEffect{TreeChanged: tc.tree}}
		w.appEnded(&ports.AppEnd{PID: 41}, "d1")
		if unchanged(w) == tc.kept || !tc.kept && w.Effect.TreeChanged != nil {
			t.Errorf("tree changed %v: %+v", tc.tree, w.Effect)
		}
	}
}
