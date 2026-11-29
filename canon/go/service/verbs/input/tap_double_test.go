package inputverbs

import (
	"testing"

	"frostline/schema"
)

// The native tap sends one press: a double tap must be refused here, never sent as a single tap.
func TestNativeTapRefusesADoubleTap(t *testing.T) {
	x, y := 1.0, 2.0
	aim := schema.TapArgs{X: &schema.NumberOrText{Number: &x}, Y: &y}
	if _, err := coordinateInput(&aim); err != nil {
		t.Fatalf("a plain tap: %v", err)
	}
	two, gap := int64(2), int64(90)
	for name, change := range map[string]func(*schema.TapArgs){
		"count": func(a *schema.TapArgs) { a.Count = &two },
		"gap":   func(a *schema.TapArgs) { a.Gap = &gap },
	} {
		args := aim
		change(&args)
		if _, err := coordinateInput(&args); err == nil {
			t.Errorf("%s: the native tap accepted a double tap", name)
		}
	}
}
