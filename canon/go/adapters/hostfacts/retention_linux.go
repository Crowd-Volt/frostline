package hostfacts

import (
	"encoding/json"
	"os"
	"path/filepath"
	"time"
)

// The records' retention pass (frostline_gc.auto) writes its stamp, and the core reads it to decide whether a launch starts one.
const (
	retentionStamp     = "gc-auto.json"    // frostline_gc.AUTO_STAMP, in the state folder
	retentionEvery     = 600 * time.Second // frostline_gc.AUTO_EVERY_S
	retentionMoreEvery = 60 * time.Second  // frostline_gc.AUTO_MORE_EVERY_S: after a pass that stopped with work left
	retentionStampMax  = 1 << 20           // the stamp holds its last pass's report, lists of spills included
)

// retentionDue is frostline_gc.auto's own wait, read from the pass's stamp: due when no pass ran (or its stamp does not read), when
// the last one is older than its wait, or when the clock went back. FROSTLINE_GC_AUTO=0, the caller's or the core's, turns it off.
// The pass checks the same stamp again itself, so a start this judges wrongly ends at once.
func retentionDue(state string, env map[string]string, now time.Time) bool {
	if env["FROSTLINE_GC_AUTO"] == "0" || os.Getenv("FROSTLINE_GC_AUTO") == "0" {
		return false
	}
	var stamp struct {
		T    float64 `json:"t"`
		More bool    `json:"more"`
	}
	b, err := readOwnFile(filepath.Join(state, retentionStamp), uint32(os.Getuid()), retentionStampMax) //nolint:gosec // the core runs as the account
	if err != nil || json.Unmarshal(b, &stamp) != nil {
		return true
	}
	wait := retentionEvery
	if stamp.More {
		wait = retentionMoreEvery
	}
	since := now.Sub(time.Unix(0, int64(stamp.T*float64(time.Second))))
	return since < 0 || since >= wait
}
