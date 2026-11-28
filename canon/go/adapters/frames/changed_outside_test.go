package frames

import (
	"testing"

	"frostline/domain/model"
)

// The grid is 6 by 12 below the 100 status rows. At 402x874 a tile is 67 by 64, and the last row takes the remainder.
func TestChangedOutsideLeavesOutTheTilesARegionTouches(t *testing.T) {
	base := Tiles{width: 402, height: 874}
	after := base
	after.hashes[26] = 1 // row 4, column 2: x 134..201, y 356..420
	region := func(x, y, w, h int64) *model.Rect {
		return &model.Rect{X: x, Y: y, Width: w, Height: h, Space: model.SpaceDisplay}
	}
	for name, test := range map[string]struct { //nolint:govet // table order
		region  *model.Rect
		changed bool
	}{
		"everywhere":       {nil, true},
		"the tile":         {region(134, 356, 67, 64), false},
		"a corner of it":   {region(200, 419, 10, 10), false},
		"touching only":    {region(201, 356, 67, 64), true},
		"the row above it": {region(0, 292, 402, 64), true},
	} {
		if changed, known := after.ChangedOutside(&base, test.region); !known || changed != test.changed {
			t.Fatalf("%s: changed %v, known %v", name, changed, known)
		}
	}
	if changed, known := base.ChangedOutside(&base, nil); changed || !known {
		t.Fatalf("an unchanged screen: changed %v, known %v", changed, known)
	}
	var missing Tiles
	if _, known := after.ChangedOutside(&missing, nil); known {
		t.Fatal("compared with a capture that never happened")
	}
	if _, known := missing.ChangedOutside(&base, nil); known {
		t.Fatal("compared a capture that never happened")
	}
}
