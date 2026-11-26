package main

import (
	"image"
	"testing"
)

func TestLookHistoryIsScopedAndReportsPixelChanges(t *testing.T) {
	t.Parallel()
	var history lookHistory
	reply := func(key string, first byte) lookLabelReply {
		return lookLabelReply{
			Verdict: "ok",
			frame:   lookFrame{key: key, pixels: []byte{first, 0, 0, 255}, size: image.Pt(1, 1)},
		}
	}
	initial := reply("device-a", 0)
	history.compare(4001, &initial)
	if string(initial.Changed) != "null" {
		t.Fatalf("first frame changed = %s", initial.Changed)
	}
	repeated := reply("device-a", 0)
	history.compare(4001, &repeated)
	if string(repeated.Changed) != "false" || repeated.ChangedShare == nil || *repeated.ChangedShare != 0 || repeated.Verdict != "unchanged" {
		t.Fatalf("repeated frame = %+v", repeated)
	}
	changed := reply("device-a", 255)
	history.compare(4001, &changed)
	if string(changed.Changed) != "true" || changed.ChangedShare == nil || *changed.ChangedShare != 1 {
		t.Fatalf("changed frame = %+v", changed)
	}
	otherOwner := reply("device-a", 255)
	history.compare(4002, &otherOwner)
	otherSession := reply("device-b", 255)
	history.compare(4001, &otherSession)
	if string(otherOwner.Changed) != "null" || string(otherSession.Changed) != "null" {
		t.Fatal("frame history crosses owner or session")
	}
}
