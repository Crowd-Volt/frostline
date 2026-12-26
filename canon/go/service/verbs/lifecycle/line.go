package lifecycleverbs

import (
	"fmt"
	"math"
	"slices"
	"strings"
	"sync"
	"time"

	"frostline/domain/load"
	"frostline/service"
)

// Line is the ups that wait in line now: each device `_admit` told to wait, with the reason. An up in line has no session record
// yet, so without this nobody but the up itself knows that it waits (somebody took 89 s of it for a hang). Admit writes it and
// `device list` shows it. It lives in this core's memory, an account's own, like Admit's held places.
type Line struct {
	at map[string]inLine // device -> its wait
	mu sync.Mutex
}

// inLine is one up's wait.
type inLine struct {
	// says is why in the words for one reader, when they are not the same for each (a phone that not every call may read of); it wins over why.
	says   func(c *service.Request) string
	since  time.Time
	asked  time.Time // its last ask: an up in line asks every 2 s
	reason load.Reason
	why    string
	pid    int // the up that asked, as grant's
	ino    uint64
}

// lineQuiet ends a wait whose up has not asked for this long and is not known to have ended.
const lineQuiet = 15 * time.Second

// wait notes that device's up was told to wait; since stays that of its first ask.
func (l *Line) wait(device string, w *inLine) {
	if l == nil {
		return
	}
	l.mu.Lock()
	defer l.mu.Unlock()
	w.since = w.asked
	if before, ok := l.at[device]; ok && before.pid == w.pid && before.ino == w.ino && w.asked.Sub(before.asked) <= lineQuiet {
		w.since = before.since
	}
	if l.at == nil {
		l.at = map[string]inLine{}
	}
	l.at[device] = *w
}

// leave ends device's wait: its up was let in.
func (l *Line) leave(device string) {
	if l == nil {
		return
	}
	l.mu.Lock()
	defer l.mu.Unlock()
	delete(l.at, device)
}

// rows are the waits of c's own devices, the longest first. runs says whether an up still does.
func (l *Line) rows(c *service.Request, now time.Time, runs func(pid int, ino uint64) bool) []map[string]any {
	if l == nil {
		return nil
	}
	l.mu.Lock()
	defer l.mu.Unlock()
	var out []map[string]any
	for device, w := range l.at {
		if now.Sub(w.asked) > lineQuiet || w.ino != 0 && !runs(w.pid, w.ino) {
			delete(l.at, device)
			continue
		}
		if _, _, mine := c.Holds(device); !mine || !c.Reaches(device) {
			continue
		}
		if w.says != nil {
			w.why = w.says(c)
		}
		out = append(out, map[string]any{
			"device": nilIfEmpty(device), "state": "waiting", "reason": w.reason, "why": w.why,
			"since": unixSeconds(w.since), "waited_s": math.Round(now.Sub(w.since).Seconds()),
		})
	}
	slices.SortFunc(out, func(a, b map[string]any) int {
		if n := int(num(b, "waited_s") - num(a, "waited_s")); n != 0 {
			return n
		}
		return strings.Compare(str(a, "device"), str(b, "device"))
	})
	return out
}

// waitingLines is `device list`'s plain text for the ups in line.
func waitingLines(res map[string]any) []string {
	rows, _ := res["waiting"].([]map[string]any)
	lines := make([]string, 0, len(rows))
	for _, w := range rows {
		name := str(w, "device")
		if name == "" {
			name = "solo"
		}
		lines = append(lines, fmt.Sprintf("  %s waits in line to start, %.0f s so far (%v): %v", name, num(w, "waited_s"), w["reason"], w["why"]))
	}
	return lines
}
