package observe

import (
	"errors"
	"testing"
)

func TestBuildRefRowsAcceptsLargeTreesThroughItsLimit(t *testing.T) {
	nodes := make([]Node, MaxRefTreeNodes+1)
	if _, err := BuildRefRows(nodes[:MaxRefTreeNodes], LabelOptions{}, "", 1); err != nil {
		t.Fatalf("tree at limit: %v", err)
	}
	if _, err := BuildRefRows(nodes, LabelOptions{}, "", 1); !errors.Is(err, ErrRefTreeTooLarge) {
		t.Fatalf("oversized tree: %v", err)
	}
}
