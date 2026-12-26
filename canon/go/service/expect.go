package service

// What the input verbs and the expect judge (service/verbs/observe) share without importing each other: an input's --expect-*
// conditions, what a sent input tells the judge, and the judge's two halves.

import (
	"context"
	"encoding/json"
	"time"

	"frostline/domain/observe"
	"frostline/schema"
)

// Duration is one duration of a reply's `time` block: what the caller gave, in app and host time.
type Duration struct { //nolint:govet // wire key order
	Given  string  `json:"given"`
	AppMS  float64 `json:"app_ms"`
	WallMS float64 `json:"wall_ms"`
}

// Conditions are an input's --expect-*, as `frostline expect` takes them: what must hold after the input.
type Conditions struct { //nolint:govet // read order
	Visible, Gone, Pixel        []string
	Timeout                     *schema.NumberOrText
	Step                        *string
	Contains, Change, Navigated bool
	// AllowUnread takes a label that was not seen for gone although a part of the app was not read.
	AllowUnread bool
}

// Asked reports whether there is a condition. --step, --expect-timeout and --expect-contains alone ask for nothing.
func (c *Conditions) Asked() bool {
	return len(c.Visible) != 0 || len(c.Gone) != 0 || len(c.Pixel) != 0 || c.Change || c.Navigated
}

// InputDone is what an input that was sent says to the judge of its conditions.
type InputDone struct { //nolint:govet // read order
	// Durations are the reply's own time echo, and Effect its effect (nil for an input that did not wait).
	Durations map[string]Duration
	Effect    json.RawMessage
	// Activity is the display's activity record as the input's settle read it, oldest first: the record keeps only the last
	// update's box, so --expect-change judges each settle read, not only the reads after the input answered.
	Activity []ActivitySample
	// Moving is a region that kept moving (x, y, width, height): it says nothing about navigation.
	Moving []int64
	// TouchesOff says why the app may not have heard the input: it took no touches where the finger went.
	TouchesOff string
}

// ActivitySample is one read of the display's activity record, and how long before the input answered it was read.
type ActivitySample struct {
	Read observe.ActivityRead
	Ago  time.Duration
}

// Expected is what a judged input found: Met and its durations when every condition holds, else Failed is the call's outcome,
// already answered.
type Expected struct { //nolint:govet // read order
	Met    json.RawMessage
	Times  map[string]Duration
	Failed *Reply
}

// Expecter judges an input's conditions as `frostline expect` does.
type Expecter interface {
	// Arm runs before the input: it refuses a mistyped condition and keeps the screen --expect-change and
	// --expect-navigated compare with. A non-nil outcome ends the call, already answered, with nothing sent.
	Arm(ctx context.Context, call *Request, started time.Time, conditions *Conditions) (Expecting, *Reply)
}

// Expecting is an armed Judge's second half.
type Expecting interface {
	// Check waits until the conditions hold after the input.
	Check(ctx context.Context, done *InputDone) Expected
}
