package main

import (
	"testing"

	"frostline/domain/locator"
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
