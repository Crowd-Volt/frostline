package hostfacts

import (
	"encoding/json"
	"os"
	"path/filepath"
	"slices"
	"strconv"
	"strings"
	"time"

	"frostline/internal/statelayout"
)

// A device's forwards are recorded one file each under its forward folder by the forward agent: NAME.json while the agent runs, and
// NAME.ended.json for an hour after one ended without being removed. A failed expectation names the forwards that are down, because
// an app that cannot reach its backend or its dev server is the likeliest reason a screen did not turn up.
const (
	forwardEndedSuffix = ".ended.json"
	forwardEndedKeep   = time.Hour
	forwardFileLimit   = 64 << 10
	forwardFileCount   = 512
)

// ForwardFolder is the folder of a device's forwards ("" is the solo device).
func ForwardFolder(state, device string) string {
	agent := statelayout.AgentRoot(state)
	if device == "" {
		return filepath.Join(agent, "forward")
	}
	return filepath.Join(agent, "devices", device, "forward")
}

type forwardRecord struct {
	ID          string          `json:"id"`
	Name        string          `json:"name"`
	Session     string          `json:"session"`
	TargetState string          `json:"target_health"`
	PID         json.RawMessage `json:"pid"`
	PIDStart    json.RawMessage `json:"pid_start"`
	EndedAt     json.RawMessage `json:"ended_at"`
}

// ForwardsDown names, as "forward-down: NAME", the forwards of the folder that are down: running ones whose target is unreachable and
// ended ones the agent did not remove (for session, theirs never expire from the list; others after an hour). With a session, only
// that session's forwards are named. Python's frostline_forward.failure_indicators: nothing is removed.
func ForwardsDown(folder, session string, now time.Time) []string {
	entries, err := os.ReadDir(folder)
	if err != nil {
		return nil
	}
	if len(entries) > forwardFileCount {
		entries = entries[:forwardFileCount]
	}
	type ended struct{ id, name, session string }
	var stopped []ended
	active := map[string]bool{}
	down := map[string]bool{}
	named := func(name, id string) string {
		if name != "" {
			return name
		}
		return id
	}
	for _, entry := range entries {
		file := entry.Name()
		if !strings.HasSuffix(file, ".json") {
			continue
		}
		record, ok := readForwardRecord(filepath.Join(folder, file))
		if strings.HasSuffix(file, forwardEndedSuffix) {
			if !ok {
				continue
			}
			at, numeric := forwardNumber(record.EndedAt)
			if !numeric || (now.Sub(time.Unix(0, int64(at*1e9))) > forwardEndedKeep && (session == "" || record.Session != session)) {
				continue
			}
			stopped = append(stopped, ended{id: record.ID, name: record.Name, session: record.Session})
			continue
		}
		if !ok || !forwardAlive(&record) {
			continue
		}
		active[record.ID] = true
		if record.TargetState == "unreachable" && (session == "" || record.Session == session) {
			down[named(record.Name, record.ID)] = true
		}
	}
	for _, row := range stopped {
		if active[row.id] || (session != "" && row.session != session) {
			continue
		}
		down[named(row.name, row.id)] = true
	}
	out := make([]string, 0, len(down))
	for name := range down {
		out = append(out, "forward-down: "+name)
	}
	slices.Sort(out)
	return out
}

func readForwardRecord(path string) (forwardRecord, bool) {
	var record forwardRecord
	info, err := os.Lstat(path)
	if err != nil || !info.Mode().IsRegular() || info.Size() > forwardFileLimit {
		return record, false
	}
	data, err := os.ReadFile(path) //nolint:gosec // a regular file of the host's own forward folder
	if err != nil || json.Unmarshal(data, &record) != nil {
		return record, false
	}
	return record, true
}

func forwardNumber(raw json.RawMessage) (float64, bool) {
	var value float64
	if json.Unmarshal(raw, &value) != nil {
		return 0, false
	}
	return value, true
}

// forwardAlive says the forward's agent still runs: its pid exists with the start time the record kept (a reused pid does not match).
func forwardAlive(record *forwardRecord) bool {
	pid, ok := forwardNumber(record.PID)
	if !ok || pid < 1 {
		return false
	}
	want := strings.Trim(string(record.PIDStart), `"`)
	return want != "" && want != "null" && processStart(int(pid)) == want
}

// processStart is the start time field of /proc/PID/stat, or "" for a process that is gone or a zombie.
func processStart(pid int) string {
	data, err := os.ReadFile("/proc/" + strconv.Itoa(pid) + "/stat") //nolint:gosec // a pid's own record
	if err != nil {
		return ""
	}
	text := string(data)
	cut := strings.LastIndex(text, ")")
	if cut < 0 {
		return ""
	}
	fields := strings.Fields(text[cut+1:])
	if len(fields) < 20 || fields[0] == "Z" || fields[0] == "X" {
		return ""
	}
	return fields[19]
}
