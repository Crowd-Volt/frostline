package main

import (
	"bytes"
	"encoding/json"
	"testing"

	"frostline/domain/model"
)

// A scroller's frame and the direction its offset grows turn with the interface: orientation 3 takes the display's
// downward direction to the right, upside-down turns it up, and portrait passes the observer's bytes through.
func TestScrollersTurnWithTheInterface(t *testing.T) {
	t.Parallel()
	raw := json.RawMessage(`[{"axes":[{"a":"y","d":[0,1],"max":300,"min":-62,"pos":-62}],"cls":"UITableView","f":[0,100,402,700]}]`)
	display := model.Geometry{Width: 402, Height: 874}
	for _, tc := range []struct {
		want        string
		orientation model.Orientation
	}{
		{string(raw), model.Portrait},
		{`[{"axes":[{"a":"y","d":[0.0,-1.0],"max":300,"min":-62,"pos":-62}],"cls":"UITableView","f":[0,74,402,700]}]`, model.UpsideDown},
		{`[{"axes":[{"a":"y","d":[1.0,0.0],"max":300,"min":-62,"pos":-62}],"cls":"UITableView","f":[100,0,700,402]}]`,
			model.LandscapeRight},
	} {
		var got, want any
		out := scrollersToInterface(raw, &display, tc.orientation)
		if err := json.Unmarshal(out, &got); err != nil {
			t.Fatal(err)
		}
		if err := json.Unmarshal([]byte(tc.want), &want); err != nil {
			t.Fatal(err)
		}
		a, _ := json.Marshal(got)
		b, _ := json.Marshal(want)
		if !bytes.Equal(a, b) {
			t.Errorf("orientation %d: %s, want %s", tc.orientation, out, tc.want)
		}
	}
}
