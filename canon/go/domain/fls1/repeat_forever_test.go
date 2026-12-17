package fls1

import (
	"testing"
)

// An infinite repeat travels as 1e38 (FLS1 refuses infinities; Core Animation's HUGE_VALF): the codec takes it as it is.
func TestRepeatForeverIsAFiniteHugeCount(t *testing.T) {
	t.Parallel()
	a := anim(Basic{To: AFloat(1)})
	a.RepeatCount, a.RepeatDuration = 1e38, 1e38
	b, err := AppendMessage(nil, Commit{Seq: 1, Ops: []Op{AnimOp{ID: 1, Key: "opacity", Anim: a}}})
	if err != nil {
		t.Fatal(err)
	}
	m, err := Decode(b, &DefaultLimits)
	if err != nil {
		t.Fatalf("1e38 refused: %v", err)
	}
	c, ok := m.(Commit)
	if !ok || len(c.Ops) != 1 {
		t.Fatalf("decoded %T", m)
	}
	op, ok := c.Ops[0].(AnimOp)
	if !ok || op.Anim.RepeatCount != 1e38 || op.Anim.RepeatDuration != 1e38 {
		t.Fatalf("decoded %+v", c.Ops[0])
	}
}
