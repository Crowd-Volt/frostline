package locator

import (
	"errors"
	"testing"
	"time"
)

func TestResolveSavedReference(t *testing.T) {
	now := time.Unix(10_000, 0)
	label := "Continue"
	row := SavedRow{Label: &label, Role: "button", Center: []float64{40, 50}}
	frame := SavedScreen{Active: true, Generation: 4, Created: 9999, Rows: map[Reference]SavedRow{"@e1": row}}
	live := map[Reference]SavedRow{"@e1": row}
	point, err := ResolveReference("@e1~s4", &frame, live, now)
	if err != nil || point.X != 40 || point.Y != 50 {
		t.Fatalf("valid saved reference: %+v, %v", point, err)
	}
	for _, ref := range []Reference{"@e1", "@e1~s3", "@e2~s4"} {
		_, err := ResolveReference(ref, &frame, live, now)
		var stale *StaleReference
		if !errors.As(err, &stale) {
			t.Errorf("%s: %v", ref, err)
		}
	}
	frame.Active = false
	if _, err := ResolveReference("@e1~s4", &frame, live, now); err == nil {
		t.Fatal("inactive reference resolved")
	}
}
