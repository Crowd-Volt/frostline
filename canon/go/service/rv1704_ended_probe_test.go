package service

import (
	"testing"

	"frostline/api/wire"
)

// REVIEW-1704 S1: `forward ended` is the root supervisor's write (frostline_core.py cmd_forward: FWD.mark_ended and
// FWD.repair_names), run as the service user straight from the lease helper. A remote token through serve must not reach it.
func TestRV1704ServeCannotMarkAForwardEnded(t *testing.T) {
	if servedForwardRead(&wire.Call{Origin: wire.OriginServe, Args: []byte(`{"action":"ended","id":"rn-8081","why":"x"}`)}) {
		t.Fatal("origin serve may run `forward ended`, which marks a live forward ended and rewires the device's DNS socket")
	}
}
