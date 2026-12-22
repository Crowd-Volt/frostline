package inputverbs_test

import (
	"bytes"
	"context"
	"errors"
	"strings"
	"testing"

	"frostline/domain/gesture"
	"frostline/domain/model"
	"frostline/domain/observe"
	"frostline/schema"
	inputverbs "frostline/service/verbs/input"
)

func TestOnlyAHoldTheControlSocketCannotPressIsALongPress(t *testing.T) {
	long, short := int64(10_001), int64(10_000)
	for hold, want := range map[*int64]bool{nil: false, &short: false, &long: true} {
		if got := inputverbs.IsLongPress(&schema.TapArgs{HoldMs: hold}); got != want {
			t.Errorf("hold %v: %v", hold, got)
		}
	}
}

func TestALongPressIsOneFingerHeldAsAPlanAndRepliesAsATap(t *testing.T) {
	b := newBox(t)
	got := b.run("p", "tap", "200", "400", "--hold-ms", "20000")
	want, _, err := gesture.FitFingers([][]gesture.Sample{{{TMS: 0, X: 200, Y: 400}, {TMS: 20000, X: 200, Y: 400}}}, 16, 402, 874)
	if err != nil {
		t.Fatal(err)
	}
	has(t, got, `"ok":true,"x":200.0,"y":400.0,"plan":7,"injector":"done",`)
	has(t, got, `"cmd":"tap"`)
	if got.outcome.Code != 0 || !bytes.Equal(b.sent[0], gesture.Encode(want)) || gesture.Duration(want) != 20000 {
		t.Fatalf("outcome %+v: the plan is not the held finger", got.outcome)
	}
	if got := b.awaits[0]; got < 30*1e9 {
		t.Fatalf("the injector is given %s for a 20 s hold", got)
	}
}

func TestALongPressOffTheScreenOrWithACountIsRefusedWithNothingSent(t *testing.T) {
	b := newBox(t)
	got := b.run("p", "tap", "600", "2100", "--hold-ms", "20000")
	has(t, got, `point 600,2100 is outside the 402x874 screen (points, not pixels)`)
	if got.outcome.Code != 2 || len(b.sent) != 0 {
		t.Fatalf("outcome %+v", got.outcome)
	}
	got = b.run("q", "tap", "200", "400", "--hold-ms", "20000", "--count", "2")
	has(t, got, `a long press is one press`)
	got = b.run("r", "tap", "200", "400", "--hold-ms", "20000", "--wait", "3")
	has(t, got, `is not available`)
	if len(b.sent) != 0 {
		t.Fatalf("%d plans", len(b.sent))
	}
}

func TestALongPressOnATextOrARefGoesWhereTheTapWouldAndAMissIsNotFound(t *testing.T) {
	b := newBox(t)
	b.resolve = &model.Point{X: 120, Y: 330, Space: model.SpaceInterface}
	got := b.run("a", "tap", "--text", "Row", "--hold-ms", "15000")
	has(t, got, `"x":120.0,"y":330.0`)
	got = b.run("b", "tap", "@e3~s1", "--hold-ms", "15000")
	has(t, got, `"x":120.0,"y":330.0,"ref":"@e3~s1"`)
	if len(b.sent) != 2 {
		t.Fatalf("%d plans", len(b.sent))
	}
	b2 := newBox(t)
	b2.resolveErr = &inputverbs.TapFallbackError{Why: "text-miss", Err: errors.New("miss")}
	got = b2.run("c", "tap", "--text", "Nowhere", "--hold-ms", "15000")
	has(t, got, `"error":"not-found","message":"no visible text 'Nowhere'"`)
	if got.outcome.Code != 7 || len(b2.sent) != 0 {
		t.Fatalf("outcome %+v", got.outcome)
	}
	b2.resolveErr = &inputverbs.TapFallbackError{Why: "text-miss", Err: errors.New("miss"), Cut: &observe.TreeCut{Slow: true}}
	has(t, b2.run("d", "tap", "--text", "Nowhere", "--hold-ms", "15000"),
		`"message":"no visible text 'Nowhere', but part of the app was not read: it answered too slowly"`)
}

func TestALongPressUnderAFrameStepTakeIsQueued(t *testing.T) {
	b := newBox(t)
	b.held = &inputverbs.HeldClock{ID: "take-1", State: "paused"}
	got := b.run("p", "tap", "200", "400", "--hold-ms", "20000")
	has(t, got, `"injector":"queued"`)
	if b.awaits[0] != 0 || strings.Contains(got.raw, `"effect"`) {
		t.Fatalf("await %s: %s", b.awaits[0], got.raw)
	}
	_ = context.Background
}
