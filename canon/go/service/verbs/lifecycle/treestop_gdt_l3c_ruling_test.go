//go:build linux && rootruling

package lifecycleverbs

import "testing"

// RULING L3c-b: the tree's timeout answer's `next` tells the lab route to run `frostline wait` / `frostline down --wait`, which
// cannot reach a tree launch (the reason lab_down exists); lab_down.py's timeout answer had no `next`.
func TestTheTreesTimeoutAnswerNamesNoCommandTheLabRouteCannotRun(t *testing.T) {
	h := newDown(t, map[string]string{soloKey: treeLiveDoc})
	h.exitGone = false
	out := h.down().treeStop(t.Context(), gdtL3cCaller(), "/tree/stack/runs", "", 1)
	if next, has := out["next"]; has {
		t.Fatalf("the lab route's timeout names a command it cannot use: %v", next)
	}
}
