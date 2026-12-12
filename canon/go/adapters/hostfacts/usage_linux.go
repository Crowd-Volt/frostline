package hostfacts

import (
	"context"
	"encoding/json"
	"math"
	"path/filepath"
	"regexp"
	"strconv"
	"strings"
	"time"

	"frostline/domain/lifecycle"
)

// launchUnitName is the name the supervisor gives a device's launch unit (frostline_unit.NAME); nothing else is read as one.
var launchUnitName = regexp.MustCompile(`^` + launchUnitPrefix + `[0-9]{8}T[0-9]{6}Z-[0-9a-f]{6}$`)

// launchUnitPrefix begins every launch unit's name (frostline_unit.PREFIX).
const launchUnitPrefix = "ios-linux-app-h85-I-"

// usageFileLimit bounds one cgroup file or stop record read for usage.
const usageFileLimit = 64 << 10

// Usage reads what one device used of the host, for `device list` (DESIGN-limits-usage C1, C2): a live device's from its launch
// unit's cgroup now, an ended device's from the counters the unit's stop hook kept (frostline_cgroup.py --stop-post writes
// unit-cgroup.json before systemd removes the cgroup). It reads only the account's own app units and the stop records of their
// own controllers under the state folder; the caller decides whose rows it asks for (custody).
type Usage struct {
	State  string
	cgroup string
	UID    uint32
}

// NewUsage is the usage reader of the account uid whose state folder is state, under the cgroup root cgroup.
func NewUsage(state, cgroup string, uid uint32) *Usage {
	return &Usage{State: state, UID: uid, cgroup: cgroup}
}

// Device is what one device used: nil when nothing could be read.
func (u *Usage) Device(of lifecycle.UsageOf, now time.Time) *lifecycle.DeviceUsage {
	var files map[string]string
	out := &lifecycle.DeviceUsage{Source: "stopped"}
	if of.Live {
		if !launchUnitName.MatchString(of.Unit) {
			return nil
		}
		files = u.liveFiles(of.Unit)
		out.Source = "live"
	} else {
		files = u.stoppedFiles(of.Unit)
	}
	if files == nil {
		return nil
	}
	if up := upSeconds(of, now); up >= 0 {
		out.UpS = ptr(round1(up))
	}
	if usec, ok := keyed(files["cpu.stat"], "usage_usec"); ok {
		out.CPUS = ptr(round1(usec / 1e6))
	}
	if peak, ok := number(files["memory.peak"]); ok {
		out.MemPeakBytes = ptr(int64(peak))
	}
	if cur, ok := number(files["memory.current"]); ok && of.Live {
		out.MemBytes = ptr(int64(cur))
	}
	if wait, ok := pressureTotal(files["cpu.pressure"]); ok && of.Live {
		out.CPUWaitS = ptr(round1(wait / 1e6))
	}
	return out
}

func ptr[T any](v T) *T { return &v }

// liveFiles reads the counters of a running launch unit; nil when it is not running.
func (u *Usage) liveFiles(unit string) map[string]string {
	id := strconv.FormatUint(uint64(u.UID), 10)
	dir := filepath.Join(u.cgroup, "user.slice", "user-"+id+".slice", "user@"+id+".service", "app.slice", unit+".service")
	out := map[string]string{}
	for _, name := range []string{"cpu.stat", "memory.current", "memory.peak", "cpu.pressure"} {
		if b, err := readCapped(filepath.Join(dir, name), usageFileLimit); err == nil {
			out[name] = string(b)
		}
	}
	if len(out) == 0 {
		return nil
	}
	return out
}

// stoppedFiles is the `cgroup.files` of the stop record of the launch unit unit: its own controller's unit-cgroup.json
// (ownController), as frostline_runs.controller_cgroup_path reads it. Never a controller run/launch.stdout names, nor a record
// in the run folder: the device can write those. Only a regular file under the state folder.
func (u *Usage) stoppedFiles(unit string) map[string]string {
	ctl, ok := ownController(u.State, unit)
	if !ok || !u.under(ctl) {
		return nil
	}
	b := u.regular(filepath.Join(ctl, "unit-cgroup.json"), usageFileLimit)
	if b == nil {
		return nil
	}
	var rec struct {
		Cgroup struct {
			Files map[string]string `json:"files"`
		} `json:"cgroup"`
	}
	if json.Unmarshal(b, &rec) != nil || len(rec.Cgroup.Files) == 0 {
		return nil
	}
	return rec.Cgroup.Files
}

// under says path is inside the state folder.
func (u *Usage) under(path string) bool {
	rel, err := filepath.Rel(u.State, filepath.Clean(path))
	return err == nil && filepath.IsLocal(rel)
}

// regular reads path (a file of a run or a controller, which a device can write) by readDeviceFile's rules, else nil.
func (u *Usage) regular(path string, limit int64) []byte {
	b, err := readDeviceFile(context.Background(), u.State, u.UID, path, limit)
	if err != nil {
		return nil
	}
	return b
}

// upSeconds is how long the device has been up (live) or was up (ended); -1 when its record does not say.
func upSeconds(of lifecycle.UsageOf, now time.Time) float64 {
	if of.Up <= 0 {
		return -1
	}
	end := float64(now.UnixNano()) / 1e9
	if !of.Live {
		if of.Ended < of.Up {
			return -1
		}
		end = of.Ended
	}
	return math.Max(0, end-of.Up)
}

// keyed is the value of key in a "key value" cgroup file (cpu.stat).
func keyed(text, key string) (float64, bool) {
	for line := range strings.SplitSeq(text, "\n") {
		if k, v, ok := strings.Cut(line, " "); ok && k == key {
			n, err := strconv.ParseFloat(strings.TrimSpace(v), 64)
			return n, err == nil
		}
	}
	return 0, false
}

// number is a one-number cgroup file (memory.peak, memory.current).
func number(text string) (float64, bool) {
	n, err := strconv.ParseFloat(strings.TrimSpace(text), 64)
	return n, err == nil
}

// pressureTotal is the `some` line's total (µs stalled) of a pressure file.
func pressureTotal(text string) (float64, bool) {
	for line := range strings.SplitSeq(text, "\n") {
		if !strings.HasPrefix(line, "some ") {
			continue
		}
		for field := range strings.FieldsSeq(line) {
			if v, ok := strings.CutPrefix(field, "total="); ok {
				n, err := strconv.ParseFloat(v, 64)
				return n, err == nil
			}
		}
	}
	return 0, false
}

func round1(f float64) float64 { return math.Round(f*10) / 10 }
