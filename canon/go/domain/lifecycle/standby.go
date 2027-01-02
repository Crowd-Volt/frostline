package lifecycle

import (
	"encoding/json"

	"frostline/domain/lazyre"
)

// unitName is a launch unit as a session record names it (no .service): the only units a standby freeze acts on.
var unitName = lazyre.New(`^ios-linux-app-[A-Za-z0-9_.@-]+$`)

// FreeStandby reads a session record: the launch unit of a warm-pool standby that is ready and free (state standby, its standby
// unclaimed and not expired, no stop asked for), and true; else "" and false. Only such a standby waits frozen
// (hostfacts.StandbyFreezer): a claim, an expiry or a stop makes it not free, and the core thaws it at that merge.
func FreeStandby(doc []byte) (string, bool) {
	var rec struct {
		Standby *struct {
			ReadyAt   float64 `json:"ready_at"`
			ClaimedAt float64 `json:"claimed_at"`
			ExpiredAt float64 `json:"expired_at"`
		} `json:"standby"`
		State  string          `json:"state"`
		Unit   string          `json:"unit"`
		StopBy json.RawMessage `json:"stop_by"`
	}
	if json.Unmarshal(doc, &rec) != nil || rec.State != StateStandby || rec.Standby == nil || rec.Standby.ReadyAt <= 0 ||
		rec.Standby.ClaimedAt != 0 || rec.Standby.ExpiredAt != 0 || !unitName.MatchString(rec.Unit) {
		return "", false
	}
	if stop := string(rec.StopBy); stop != "" && stop != "null" {
		return "", false
	}
	return rec.Unit, true
}
