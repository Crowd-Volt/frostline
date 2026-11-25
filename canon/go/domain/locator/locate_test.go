package locator

import (
	"testing"

	"frostline/domain/model"
)

func TestLocateRanksAndRefusesAmbiguousTargets(t *testing.T) {
	accented, add := "Café — Résumé!", "Add"
	rows := []Row{
		{Label: &accented, Role: "button", Center: model.Point{X: 200, Y: 80, Space: model.SpaceInterface}},
		{Label: &add, Role: "button", Center: model.Point{X: 100, Y: 200, Space: model.SpaceInterface}},
		{Label: &add, Role: "button", Center: model.Point{X: 300, Y: 200, Space: model.SpaceInterface}},
	}
	for _, test := range []struct {
		query string
		match int
	}{
		{query: "cafe resume", match: 0},
		{query: "Add", match: -1},
		{query: "the second Add button", match: 2},
	} {
		t.Run(test.query, func(t *testing.T) {
			got, err := New().Locate(rows, test.query, 402, 874, AnyTarget)
			if err != nil {
				t.Fatal(err)
			}
			if got.Resolved != (test.match >= 0) {
				t.Fatalf("unexpected resolution: %+v", got)
			}
			if got.Resolved && (len(got.Candidates) == 0 || got.Candidates[0].Index != test.match) {
				t.Fatalf("unexpected match: %+v", got)
			}
		})
	}
}
