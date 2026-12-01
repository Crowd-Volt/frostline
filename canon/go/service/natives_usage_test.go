package service

import (
	"context"
	"errors"
	"testing"
)

// A verb the read stage refuses must say what it refuses of its own arguments before the device is asked (Native.Usage), or that it has
// nothing to refuse (NoUsage): a verb added without either does not register.
func TestAReadTheStageRefusesDeclaresItsUsageCheck(t *testing.T) {
	handle := func(context.Context, *Request) (Reply, error) { return Reply{}, nil }
	base := Native{Name: "look", Handle: handle, Repeat: ReadOnly, Gate: LateRead, Read: ReadRefused}
	if _, err := NewNatives(base); !errors.Is(err, ErrNative) {
		t.Fatalf("a refused read with no usage check registered: %v", err)
	}
	base.Usage = NoUsage
	if _, err := NewNatives(base); err != nil {
		t.Fatalf("a refused read that declares NoUsage was refused: %v", err)
	}
}
