package main

import (
	"testing"

	"frostline/adapters/guest"
	"frostline/domain/locator"
	"frostline/domain/model"
	"frostline/domain/observe"
)

func TestSavedScreenOfKeepsRowsAndFrameFields(t *testing.T) {
	t.Parallel()
	label := "Log\nIn"
	frame := observe.RefFrame{
		Rows:  map[string]observe.RefRow{"@e3": {Label: &label, Role: "button", Base: "@e3", Ref: "@e3~s7", Center: [2]float64{201, 798}}},
		Scope: "buttons", Time: 12.5, Generation: 7, Active: true,
	}
	got := savedScreenOf(&frame)
	row, ok := got.Rows[locator.Reference("@e3")]
	if !ok || row.Label == nil || *row.Label != label || row.Role != "button" || len(row.Center) != 2 || row.Center[0] != 201 || row.Center[1] != 798 {
		t.Fatalf("row = %+v, %v", row, ok)
	}
	if got.Scope != "buttons" || got.Generation != 7 || got.Created != 12.5 || !got.Active {
		t.Fatalf("screen = %+v", got)
	}
}

func TestSavedScreenOfAnEmptyFrameHasNoRows(t *testing.T) {
	t.Parallel()
	got := savedScreenOf(&observe.RefFrame{})
	if len(got.Rows) != 0 || got.Active || got.Generation != 0 {
		t.Fatalf("screen = %+v", got)
	}
}

// The screens a tap, a swipe and a key compare carry what was not read of them, or a cut look passes for a whole one.
func TestScreenOfSaysWhatWasNotRead(t *testing.T) {
	t.Parallel()
	for mark, cut := range map[string]bool{`"ax_budget_hit":true`: true, `"ax_skipped":1,"ax_slow":["Shop.List"]`: true, `"ax_skipped":0`: false} {
		checked, err := guest.ValidateTree([]byte(`{"status":"ok","nodes":[{"i":0,"c":[60,20],"f":[40,10,40,20],"label":"9:41","vis":true}],` + mark + `}`))
		if err != nil {
			t.Fatal(err)
		}
		tree, ok := checked.Value()
		if !ok {
			t.Fatalf("%s: no tree", mark)
		}
		if screen := screenOf(&tree, model.Geometry{Width: 402, Height: 874}, model.Portrait); (screen.Cut != nil) != cut {
			t.Errorf("%s: cut %+v", mark, screen.Cut)
		}
	}
}
