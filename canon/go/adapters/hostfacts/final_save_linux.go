package hostfacts

import (
	"bytes"
	"context"
	"encoding/json"
	"fmt"
	"io"
	"strings"
	"unicode"

	"frostline/adapters/guest"
)

// finalSaveRecord is what the runner writes of the teardown's save of the app's data (runner/run.sh: appdata.py save, its
// stdout and stderr), in the run's record folder.
const finalSaveRecord = "appdata-save.json"

// FinalSave reads whether the teardown of a run saved the app's data, and why not; of a save that left something out, what. A record that is not there or cannot be read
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
		Why     string `json:"why"`
		Error   string `json:"error"`
		LeftOut []struct {
			Name  string `json:"name"`
			Older bool   `json:"older"`
		} `json:"left_out"`
		Count int  `json:"left_out_count"`
		Saved bool `json:"saved"`
	}
	if json.Unmarshal(lines[len(lines)-1], &answer) != nil {
		return false, "the save did not answer: " + saveWords(string(lines[len(lines)-1]))
	}
	if answer.Saved {
		var names []string
		for _, entry := range answer.LeftOut[:min(len(answer.LeftOut), 3)] { // a name is the app's own words
			kept := " (no older copy)"
			if entry.Older {
				kept = " (the older copy stays)"
			}
			names = append(names, saveWords(entry.Name)+kept)
		}
		if more := answer.Count - len(names); more > 0 && len(names) > 0 {
			names = append(names, fmt.Sprintf("%d more", more))
		}
		return true, strings.Join(names, ", ")
	}
	if why := saveWords(answer.Why); why != "" {
		return false, why
	}
	if words := saveWords(answer.Error); words != "" { // appdata.py's own words for it (a full disk)
		return false, "the save failed: " + words
	}
	return false, "the save failed"
}

// saveWordsLimit caps the record's words in the relaunch message.
const saveWordsLimit = 200

// saveWords is text from the record as the relaunch message quotes it to the operator's terminal: one line of printable
// characters, at most saveWordsLimit of them. The record is in the app's run folder, so its teardown could write anything there,
// up to finalSaveLimit, terminal escape codes included.
func saveWords(text string) string {
	text = strings.Map(func(r rune) rune {
		switch {
		case unicode.IsSpace(r):
			return ' '
		case !unicode.IsPrint(r):
			return -1
		}
		return r
	}, text)
	if runes := []rune(text); len(runes) > saveWordsLimit {
		return string(runes[:saveWordsLimit]) + "..."
	}
	return text
}
