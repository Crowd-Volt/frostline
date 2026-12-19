package lifecycle

import "testing"

func TestFreeStandbyIsAReadyUnclaimedStandbyNoStopAskedFor(t *testing.T) {
	t.Parallel()
	const unit = "ios-linux-app-h85-I-a"
	for doc, want := range map[string]bool{
		`{"state":"standby","unit":"` + unit + `","standby":{"ready_at":1}}`:                     true,
		`{"state":"standby","unit":"` + unit + `","standby":{"ready_at":1},"stop_by":null}`:      true,
		`{"state":"launching","unit":"` + unit + `","standby":{"ready_at":1}}`:                   false, // booting, or a claim
		`{"state":"standby","unit":"` + unit + `","standby":{}}`:                                 false, // not ready
		`{"state":"standby","unit":"` + unit + `","standby":{"ready_at":1,"claimed_at":2}}`:      false,
		`{"state":"standby","unit":"` + unit + `","standby":{"ready_at":1,"expired_at":2}}`:      false,
		`{"state":"standby","unit":"` + unit + `","standby":{"ready_at":1},"stop_by":{"why":1}}`: false,
		`{"state":"standby","unit":"` + unit + `","standby":false}`:                              false,
		`{"state":"standby","unit":"other.service","standby":{"ready_at":1}}`:                    false, // never a unit of the device's own form
		`{"state":"standby","unit":"ios-linux-app-../x","standby":{"ready_at":1}}`:               false,
		`not json`: false,
	} {
		got, free := FreeStandby([]byte(doc))
		if free != want || free && got != unit || !free && got != "" {
			t.Errorf("FreeStandby(%s) = %q %v, want free %v", doc, got, free, want)
		}
	}
}
