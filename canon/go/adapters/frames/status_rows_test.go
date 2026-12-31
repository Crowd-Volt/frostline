package frames_test

import (
	"bytes"
	"crypto/sha256"
	"image"
	"testing"

	"frostline/adapters/frames"
	"frostline/adapters/guest"
	"frostline/domain/model"
	"frostline/schema"
)

// titleRead reads a black capture of a screen, or one with a single red dot at 150, 20: the tiles and the content of it.
func titleRead(t *testing.T, screen *schema.Screen, dot bool) (*frames.Tiles, *frames.Content) {
	t.Helper()
	raw := make([]byte, screen.Width*screen.Height*4)
	if dot {
		raw[(20*screen.Width+150)*4] = 0xff
	}
	checked, err := guest.ValidatePixels(t.Context(), bytes.NewReader(raw), image.Pt(screen.Width, screen.Height), int64(len(raw)),
		guest.RGBA8, sha256.Sum256(raw))
	if err != nil {
		t.Fatal(err)
	}
	geometry := model.Geometry{Width: int64(screen.Width), Height: int64(screen.Height), Orientation: model.Portrait}
	tiles, err := frames.ReadTiles(&checked, geometry)
	if err != nil {
		t.Fatal(err)
	}
	content, err := frames.ReadContent(&checked, geometry)
	if err != nil {
		t.Fatal(err)
	}
	return &tiles, &content
}

// The tiles and the exact box take in the first rows of the outer screen of a phone that folds, and of no other device type.
func TestTheFirstRowsAreContentWhereTheClockStandsAtTheSide(t *testing.T) {
	t.Parallel()
	for i := range schema.Screens {
		screen := &schema.Screens[i]
		beside := screen.ID == "iphone-duo-closed"
		tiles, content := titleRead(t, screen, false)
		dotTiles, dotContent := titleRead(t, screen, true)
		if diff, err := dotTiles.Diff(tiles); err != nil || (diff.Changed != nil) != beside {
			t.Errorf("%s: the tiles that changed: %+v, %v", screen.ID, diff.Changed, err)
		}
		if outside, known := dotTiles.ChangedOutside(tiles, nil); !known || outside != beside {
			t.Errorf("%s: changed outside: %v, %v", screen.ID, outside, known)
		}
		box, changed := dotContent.ChangeBox(content)
		if want := (model.Rect{X: 150, Y: 20, Width: 1, Height: 1, Space: model.SpaceDisplay}); changed != beside || beside && box != want {
			t.Errorf("%s: the box: %+v, %v", screen.ID, box, changed)
		}
	}
}
