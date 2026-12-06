package hostfacts

import (
	"bytes"
	"context"
	"encoding/json"
	"io"

	"frostline/adapters/guest"
)

// finalSaveRecord is what the runner writes of the teardown's save of the app's data (runner/run.sh: appdata.py save, its
// stdout and stderr), in the run's record folder.
const finalSaveRecord = "appdata-save.json"

// FinalSave reads whether the teardown of a run saved the app's data, and why not. A record that is not there or cannot be read
// is no save. The file is in the run folder, so a forged line does no more than word the app's own restart.
func FinalSave(state string, uid uint32) func(ctx context.Context, run string) (saved bool, why string) {
	return func(ctx context.Context, run string) (bool, string) {
		folder, _, err := refFrameDir(&ControlSession{Run: run, Endpoint: ControlEndpoint{Root: state, UID: uid}})
		if err != nil {
			return false, "the run's folder cannot be read"
		}
		defer func() { _ = folder.Close() }()
		records, err := guest.Open(ctx, folder, "run", uid)
		if err != nil {
			return false, "the run's records cannot be read"
		}
		defer func() { _ = records.Close() }()
		snapshot, err := records.ReadFile(ctx, finalSaveRecord, finalSaveLimit)
		if guest.IsMissing(err) {
			return false, "the stop wrote no record of a save"
		}
		if err != nil {
			return false, "the save's record cannot be read"
		}
		body, err := io.ReadAll(snapshot.Reader())
		if err != nil {
			return false, "the save's record cannot be read"
		}
		return savedBy(body)
	}
}

const finalSaveLimit = 64 << 10

// savedBy reads the record's last line, the save's one JSON answer; anything before it is the save's warnings.
func savedBy(body []byte) (bool, string) {
	lines := bytes.Split(bytes.TrimSpace(body), []byte("\n"))
	var answer struct {
		Why   string `json:"why"`
		Error string `json:"error"`
		Saved bool   `json:"saved"`
	}
	if json.Unmarshal(lines[len(lines)-1], &answer) != nil {
		last := lines[len(lines)-1]
		return false, "the save did not answer: " + string(last[:min(len(last), 200)])
	}
	if !answer.Saved && answer.Why == "" {
		answer.Why = "the save failed"
		if answer.Error != "" { // appdata.py's own words for it (a full disk)
			answer.Why += ": " + answer.Error[:min(len(answer.Error), 200)]
		}
	}
	return answer.Saved, answer.Why
}
